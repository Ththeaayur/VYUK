"""VYUK's own phone companion (R7-5, kovrel pattern).

The pattern, not the code: kovrel (Nyxaliths/kovrel, MIT) is a
Windows-only Python server that turns a phone browser into a remote
for the PC — live screen, touchpad, keyboard, media, files,
clipboard, macros, lock/sleep/shutdown, QR+PIN pairing, no app, no
account, no cloud. Nothing in it can be adopted wholesale (it is a
standalone server with its own input/screen/file code); what is
built here is VYUK's own code for the same shape, reusing the
tree's existing control stack instead of reimplementing it — and,
since GAPS-9, through the funnel tools of the same names
(mouse_control, type_text, press_hotkey, media_control,
set_volume_level, read_clipboard, write_clipboard, lock_screen,
power_control) via ToolRegistry.execute, with the same
input-blocked and focus guards, the same confirm gate, ledger
and receipt as every other caller:

- screen -> control_system._capture_screen_bytes (the same
  vision_manager capture take_screenshot uses), under the
  capture guard, first frame served logged;
- files -> the server's own rooted reads, every access logged;
- QR pairing -> core/qr_encode.py (VYUK's own byte-mode encoder,
  verified byte-for-byte against the PyPI `qrcode` oracle).

Gap this closes (proven read-only before writing):
- no phone surface anywhere (the word "phone" in core+gui is only
  adjectives inside skill descriptions);
- no QR pairing (the only QR code is read_qr_code, a read-only
  DECODER for image files);
- no LAN server (the only http.server in the tree is
  core/webengine_proxy.py, a localhost proxy for the removed
  WebEngine view);
- no screen streaming (only still screenshots + OCR).

Security — the load-bearing part (a network listener on his
laptop), fail-closed throughout:
- LAN-only by default: the server binds the machine's private LAN
  address (never 0.0.0.0, never a public address — a non-private
  address refuses to start). Away-from-home access via Tailscale
  is OUT of scope for this batch (LAN only).
- PIN-gated pairing: a fresh random 6-digit PIN per start, shown
  only in the pairing dialog on the laptop screen (state-bus
  event to the main window, with the QR code). The PIN never
  rides a tool result, so it never enters model context and is
  never spoken; it is never stored in a file, never logged, and
  dies with the server. With no window listening there is no
  surface to show it on and the start result says so plainly
  instead of leaking it. Five wrong PINs from one address lock
  that address out for 60 s.
- Session tokens: random 32-byte tokens, httpOnly cookies, at
  most 3 paired devices, 8-hour expiry, invalidated on stop.
- The listener never starts without his explicit action: the
  start_companion tool call (or the palette entry for it) IS the
  opt-in, and there is no auto-start, no durable grant, no
  background start. Every start is a fresh explicit action.
- Screen sharing is consent-gated twice: once at start through
  capture_guard.ensure_capture_allowed("screenshot_save") (the
  durable screen denial, the sensitive-window denylist and the
  capture policy all apply — a denial turns the screen OFF for
  the session while the rest of the companion still works), and
  once per frame through capture_guard.foreground_capture_block()
  (a denylisted foreground window serves a refusal, never the
  frame). While the screen is shared the on-screen capture
  indicator is live (note_capture_started/ended).
- Lock/sleep/shutdown: lock is one tap; sleep, shutdown and
  restart pop the desktop confirmation (the funnel gates
  power_control wholesale, exactly as it does for a voice
  request); shutdown/restart ALSO need a second confirm tap on
  the phone AND confirm=true in the request.
- One funnel, one gate (GAPS-9, flaw #1): every action the phone
  can take that has a funnel tool — mouse, type, keys, media,
  volume, clipboard, lock, power — runs through
  ToolRegistry.execute, the same funnel every other caller uses,
  with the same schema validation, permission and folder-scope
  stages, confirm gate, money guard, ledger and receipt. The
  companion used to call the desktop functions directly (a
  complete funnel bypass: a paired phone could shut the laptop
  down with no desktop approval and no record anywhere). It no
  longer does. A confirm-gated action from the phone pops the
  desktop confirmation and the phone's request waits up to 60 s
  for the owner's answer; no handler, a decline, or a timeout
  refuses it and nothing runs. Two things have no funnel tool
  and stay server-side, with their own guards and an
  activity-log line each: the screen (the funnel's
  take_screenshot pushes bytes to the frame sink and cannot
  return a JPEG to the phone; the capture guard still applies,
  and the first frame served in a session is logged) and files
  (no tool serves a local file to a phone; the owner's explicit
  per-start files_root grant, rooted, 50 MB cap each way,
  every list/download logged). /api/status is server-state
  introspection, polled every 2 s — it changes nothing and is
  not a funnel call.
- Files are rooted: no files_root configured means
  no file access at all; a configured root allows listing,
  downloading AND uploading under that root only (no traversal, no
  delete, 50 MB cap each way). Uploaded files become the laptop's
  current-file context (Phase 19 item 11).
- No cloud, no account, no telemetry: the server serves one HTML
  page with no external assets and makes no outbound request.

Honest limits of this batch (not hidden):
- The screen refreshes by polling (~1 frame per second, 500 ms
  throttle) — kovrel's ~30 fps MJPEG stream is NOT built here;
  a faster stream is owed work, not claimed.
- Custom macros are NOT built: the phone offers the built-in
  action buttons only. A macro (owner-configured named funnel
  calls from the phone) needs its own config + allow-list
  decision and is owed.
- The phone's clipboard box shows the funnel's clipboard
  description (truncated with the total stated, secret-looking
  values masked) rather than the raw text — the same description
  VYUK gives in chat. That is what routing the read through the
  funnel costs; it is also what buys the masking.
- Files are uploadable as well as downloadable (Phase 19 item 11):
  POST /api/files/upload, same root/cap/audit as download. Delete
  is still owed.
- Volume is an absolute slider (percent): the tree has no volume
  getter, so there is no honest up/down step.
- The pairing dialog is minimal: URL, PIN and the QR image in
  one window dialog, shown on start and again on
  companion_pairing, closed on stop. It needs the VYUK window
  running; headless there is no PIN surface by design.
"""

from __future__ import annotations

import ipaddress
import json
import os
import secrets
import socket
import stat
import sys
import threading
import unicodedata

from . import store_base
from .plain_errors import plain_error_text
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .skills_media_helpers import _DATA_DIR
from core.funnel.tools_registry_core import _funnel_only_fn


_DEFAULT_PORT = 8765
_PORT_SCAN_END = 8799
_PIN_LENGTH = 6
_MAX_DEVICES = 3
_SESSION_TTL_S = 8 * 3600
_PIN_LOCKOUT_AFTER = 5
_PIN_LOCKOUT_S = 60
_PIN_WINDOW_S = 600
_PIN_ROTATE_AFTER = 25
_PIN_TTL_S = 15 * 60
_TOKEN_REBIND_SILENCE_S = 30
_RFC1918_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_BIND_NETWORKS = _RFC1918_NETWORKS + (
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
)
_CLIENT_NETWORKS = _BIND_NETWORKS + (
    ipaddress.ip_network("127.0.0.0/8"),
)
_MAX_CONNECTIONS = 32
_MAX_TOKEN_IP_CHANGES = 8
_LIST_ENTRIES_MAX = 2000
_LIST_SCAN_MAX = 20000
_KEYS_MAX_CHARS = 100
_CLOCK_SKEW_S = 5
_SCREEN_MIN_INTERVAL_S = 0.5
_MAX_BODY_BYTES = 64 * 1024
_TYPE_MAX_CHARS = 2000
_CLIPBOARD_READ_MAX = 4000
_CLIPBOARD_WRITE_MAX = 60_000
_FILE_DOWNLOAD_MAX_BYTES = 50 * 1024 * 1024
# Phase 19 item 11 (R-19-11b): the upload cap matches the download
# cap — 50 MB, same root, same audit, POST instead of GET.
_FILE_UPLOAD_MAX_BYTES = 50 * 1024 * 1024
_QR_FILENAME = "companion_qr.png"
_COOKIE_NAME = "vyuk-companion"
# Phase 16 (16e) Route B: the PC -> phone notify banner — a short
# line of text, shown on the phone page's next poll, expiring
# after 5 minutes so a stale banner never lingers.
_NOTIFY_MAX_CHARS = 280
_NOTIFY_TTL_S = 5 * 60


def _finite_stamp(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number

# Mac Phase 6 (Group C) — the macOS firewall prompt (plan loophole
# L-M3). Binding a LAN port makes macOS ask once whether VYUK may
# accept incoming connections. A Deny does NOT fail the bind and
# does NOT crash or hang the start: the server still listens, the
# phone just cannot connect. macOS gives the app no API to learn
# the user's answer, so the flow documents the expected prompt
# before it matters (first start, once — marker file next to the
# QR) and names the fix path in every status() on darwin, instead
# of pretending to detect the denial.
_MAC_FIREWALL_PROMPT_TEXT = (
    "On this Mac, macOS asks once when the companion first "
    "listens: \u201cDo you want the application VYUK.app to accept "
    "incoming network connections?\u201d \u2014 click Allow so your "
    "phone can reach this laptop. If you click Deny, the companion "
    "still starts, but the phone cannot connect; allow it later in "
    "System Settings \u2192 Network \u2192 Firewall \u2192 Options "
    "\u2192 VYUK.")
_MAC_FIREWALL_FIX = ("System Settings \u2192 Network \u2192 Firewall "
                    "\u2192 Options \u2192 VYUK")
_MAC_FIREWALL_MARKER = "companion_firewall_explained"


def mac_firewall_prompt_text(platform=None):
    """The expected macOS firewall prompt, in plain words, or
    None off macOS. `platform` is a test seam (None =
    sys.platform)."""
    if (platform if platform is not None else sys.platform) != "darwin":
        return None
    return _MAC_FIREWALL_PROMPT_TEXT


def mac_firewall_fix_path(platform=None):
    """Where to allow VYUK in after a firewall Deny, or None off
    macOS."""
    if (platform if platform is not None else sys.platform) != "darwin":
        return None
    return _MAC_FIREWALL_FIX


def _mac_firewall_first_start_note(platform=None):
    """The firewall explainer for a first companion start on
    macOS, or \"\" when it was already shown or this is not a
    Mac. The marker lives next to the QR file (the companion's
    data dir); a marker that cannot be written still returns
    the note — explaining twice beats never explaining."""
    if (platform if platform is not None else sys.platform) != "darwin":
        return ""
    try:
        marker = Path(_DATA_DIR) / _MAC_FIREWALL_MARKER
    except Exception:  # noqa: BLE001 — no marker path, explain anyway
        return _MAC_FIREWALL_PROMPT_TEXT
    try:
        if marker.is_file():
            return ""
    except Exception:  # noqa: BLE001 — an unreadable marker explains again
        return _MAC_FIREWALL_PROMPT_TEXT
    try:
        store_base.atomic_write(marker, "explained\n")
    except Exception:  # noqa: BLE001 — marker write is best-effort
        pass
    return _MAC_FIREWALL_PROMPT_TEXT


# ---------------------------------------------------------------------------
# Phone UI (one page, no external assets; the JS asks /api/status and
# shows the pairing form or the control panels accordingly)
# ---------------------------------------------------------------------------
_PHONE_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>VYUK Companion</title>
<style>
body{font-family:system-ui,sans-serif;background:#0b1220;color:#e8f4ff;margin:0;padding:12px}
h1{font-size:18px;margin:4px 0 12px;color:#35d6ff}
button{background:#12314a;color:#e8f4ff;border:1px solid #35d6ff;border-radius:8px;padding:10px 14px;margin:4px;font-size:15px;min-height:44px;min-width:44px}
button:active{background:#1d4a68}
input,textarea{width:100%;box-sizing:border-box;background:#0f1c2e;color:#e8f4ff;border:1px solid #35d6ff;border-radius:8px;padding:10px;font-size:15px;margin:4px 0;min-height:44px}
a{display:inline-block;padding:12px 4px}
#screen{-webkit-touch-callout:none;user-select:none;-webkit-user-select:none}
#screen{width:100%;border:1px solid #35d6ff;border-radius:8px;background:#000}
#pad{height:180px;border:1px solid #35d6ff;border-radius:8px;background:#0f1c2e;touch-action:none;display:flex;align-items:center;justify-content:center;color:#7fb8d4;margin:8px 0;user-select:none;-webkit-user-select:none;-webkit-touch-callout:none;text-align:center;padding:8px}
section{margin:14px 0}.row{display:flex;flex-wrap:wrap}
#msg{color:#ffb347;min-height:1.2em}
.small{font-size:13px;color:#7fb8d4}
</style></head><body>
<h1>VYUK Companion</h1>
<div id="msg"></div>
<div id="notify" style="display:none;background:#12314a;border:1px solid #ffb347;border-radius:8px;padding:10px;margin:8px 0"></div>
<div id="pair" style="display:none"><section>
<p>Enter the 6-digit PIN shown on the laptop to pair this phone.</p>
<input id="pin" inputmode="numeric" autocomplete="off" maxlength="6" placeholder="PIN">
<button onclick="pair()">Pair</button></section></div>
<div id="ctl" style="display:none">
<section><img id="screen" alt="Laptop screen"><div class="small" id="screen-note"></div></section>
<section><div id="pad">Touchpad - drag to move, tap to click, hold then release for right-click, hold and drag to drag, two fingers to scroll or right-click</div></section>
<section><input id="typebox" placeholder="Type on the laptop…" autocomplete="off">
<button onclick="typeText()">Send</button>
<div class="row"><button onclick="sendKey('enter')">Enter</button>
<button onclick="sendKey('tab')">Tab</button><button onclick="sendKey('esc')">Esc</button>
<button onclick="sendKey('ctrl+c')">Ctrl+C</button><button onclick="sendKey('ctrl+v')">Ctrl+V</button>
<button onclick="sendKey('alt+tab')">Alt+Tab</button></div></section>
<section><div class="row"><button onclick="media('play_pause')">⏯</button>
<button onclick="media('previous')">⏮</button><button onclick="media('next')">⏭</button>
<button onclick="media('stop')">⏹</button></div>
<label class="small">Volume <span id="volval"></span></label>
<input type="range" min="0" max="100" value="50" id="vol" oninput="volval.innerText=this.value+'%'" onchange="setVol(this.value)"></section>
<section><textarea id="clip" rows="3" placeholder="Clipboard"></textarea>
<div class="row"><button onclick="getClip()">Get clipboard</button>
<button onclick="setClip()">Set clipboard</button></div></section>
<section id="filesec" style="display:none"><b>Files</b><div id="files"></div>
<div class="small">Upload a file to the laptop (50 MB max):</div>
<input type="file" id="upfile"><button onclick="uploadFile()">Upload</button></section>
<section><div class="row"><button onclick="power('lock')">Lock</button>
<button onclick="power('sleep')">Sleep</button>
<button onclick="power('shutdown')">Shutdown</button>
<button onclick="power('restart')">Restart</button>
<button onclick="unpair()">Unpair</button></div></section>
</div>
<script>
let paired=false;
let seenNotify=null;
async function api(path,body){
  const r=await fetch(path,{method:body?'POST':'GET',headers:{'Content-Type':'application/json'},
    body:body?JSON.stringify(body):undefined});
  const t=await r.text(); let j=null; try{j=JSON.parse(t)}catch(e){}
  return {ok:r.ok,status:r.status,data:j||{raw:t}};
}
function say(m){document.getElementById('msg').textContent=m||''}
async function refresh(){
  const s=await api('/api/status');
  if(!s.ok){paired=false;document.getElementById('pair').style.display='block';
    document.getElementById('ctl').style.display='none';return;}
  paired=true;document.getElementById('pair').style.display='none';
  document.getElementById('ctl').style.display='block';
  const st=s.data;
  // Phase 16 (16e) Route B: a banner from the laptop, shown on
  // the next poll. Tap it to dismiss; it stays dismissed until
  // a new banner arrives.
  const nb=document.getElementById('notify');
  const n=st.notify;
  if(n&&n.id!==seenNotify){nb.style.display='block';
    nb.textContent='From your laptop: '+(n.text||'');
    nb.onclick=function(){seenNotify=n.id;nb.style.display='none';};}
  else if(!n){nb.style.display='none';}
  document.getElementById('screen-note').textContent=st.screen_on?
    'Live screen (about 1 frame per second)':'Screen sharing is off — '+ (st.screen_reason||'');
  document.getElementById('filesec').style.display=st.files_on?'block':'none';
  if(st.screen_on)document.getElementById('screen').src='/screen.jpg?t='+Date.now();
  if(st.files_on)listFiles('');
}
async function pair(){
  const pin=document.getElementById('pin').value.trim();
  const r=await api('/api/pair',{pin});
  if(r.ok){say('Paired.');refresh();}else say('Pairing failed: '+(r.data.error||r.status));
}
async function typeText(){
  const el=document.getElementById('typebox');
  const r=await api('/api/type',{text:el.value});
  say(r.ok?'Typed.':'Failed: '+(r.data.error||r.status)); el.value='';
}
async function sendKey(keys){const r=await api('/api/key',{keys});say(r.ok?'':'Failed: '+(r.data.error||r.status));}
async function media(a){const r=await api('/api/media',{action:a});say(r.ok?(r.data.result||''):'Failed: '+(r.data.error||r.status));}
async function setVol(p){const r=await api('/api/media',{percent:Number(p)});say(r.ok?(r.data.result||('Volume '+p+'%.')):'Failed: '+(r.data.error||r.status));}
async function getClip(){const r=await api('/api/clipboard');if(r.ok)document.getElementById('clip').value=r.data.text||'';else say('Failed: '+(r.data.error||r.status));}
async function setClip(){const r=await api('/api/clipboard',{text:document.getElementById('clip').value});say(r.ok?'Clipboard set.':'Failed: '+(r.data.error||r.status));}
async function listFiles(path){
  const r=await api('/api/files?path='+encodeURIComponent(path||''));
  const box=document.getElementById('files');
  box.textContent='';
  if(!r.ok){box.textContent='Files unavailable.';return;}
  const d=r.data;
  if(d.parent!==null){
    const up=document.createElement('button');
    up.textContent='.. up';
    up.onclick=function(){listFiles(d.parent);};
    box.appendChild(up);
  }
  for(const e of d.entries){
    const row=document.createElement('div');
    if(e.kind==='dir'){
      const b=document.createElement('button');
      b.textContent='📁 '+e.name;
      b.onclick=function(){listFiles(e.path);};
      row.appendChild(b);
    }else{
      const a=document.createElement('a');
      a.style.color='#35d6ff';
      a.href='/api/files/download?path='+encodeURIComponent(e.path);
      a.textContent=e.name;
      row.appendChild(a);
      row.appendChild(document.createTextNode(' ('+e.size+' B)'));
    }
    box.appendChild(row);
  }
  if(!d.entries.length)box.textContent='(empty)';
  if(d.truncated){
    const note=document.createElement('div');
    note.className='small';
    note.textContent='Showing the first '+d.entries.length+' entries.';
    box.appendChild(note);
  }
}
async function uploadFile(){
  const el=document.getElementById('upfile');
  if(!el.files.length){say('Choose a file first.');return;}
  const fd=new FormData(); fd.append('file',el.files[0]);
  const r=await fetch('/api/files/upload',{method:'POST',body:fd});
  let j=null; try{j=await r.json()}catch(e){}
  say(r.ok?('Uploaded '+j.name+' ('+j.size+' B) — the laptop has it now.'):
    ('Upload failed: '+((j&&j.error)||r.status)));
  el.value=''; if(r.ok)listFiles('');
}
async function power(a){
  if((a==='shutdown'||a==='restart')&&!confirm('Really '+a+' the laptop?'))return;
  const r=await api('/api/power',{action:a,confirm:true});
  say(r.ok?r.data.result:'Failed: '+(r.data.error||r.status));
}
async function unpair(){await api('/api/unpair',{});location.reload();}
let lastX=0,lastY=0,startX=0,startY=0,moved=false,holding=false;
let twoFinger=false,scrolled=false,cancelled=false,startAt=0;
let holdTimer=null,accX=0,accY=0,dragX=0,dragY=0,lastTwoY=0,scrollAcc=0;
const pad=document.getElementById('pad');
async function padAction(action,extra){
  const r=await api('/api/touch',Object.assign({action:action},extra||{}));
  if(!r.ok)say('Failed: '+(r.data.error||r.status));
}
function padReset(){
  if(holdTimer){clearTimeout(holdTimer);holdTimer=null;}
  moved=false;holding=false;twoFinger=false;scrolled=false;
  cancelled=false;accX=0;accY=0;dragX=0;dragY=0;scrollAcc=0;
}
pad.addEventListener('contextmenu',e=>e.preventDefault());
pad.addEventListener('touchstart',e=>{
  e.preventDefault();
  if(e.touches.length===2){
    if(holdTimer){clearTimeout(holdTimer);holdTimer=null;}
    twoFinger=true;holding=false;scrolled=moved;scrollAcc=0;startAt=Date.now();
    lastTwoY=(e.touches[0].clientY+e.touches[1].clientY)/2;
    return;
  }
  if(e.touches.length>2){cancelled=true;return;}
  const t=e.touches[0];
  padReset();
  lastX=startX=t.clientX;lastY=startY=t.clientY;startAt=Date.now();
  holdTimer=setTimeout(()=>{
    if(!moved&&!twoFinger&&!cancelled){
      holding=true;
      say('Holding: release for right-click, or drag to drag.');
    }
  },550);
},{passive:false});
pad.addEventListener('touchmove',e=>{
  e.preventDefault();
  if(twoFinger&&e.touches.length>=2){
    const y=(e.touches[0].clientY+e.touches[1].clientY)/2;
    scrollAcc+=y-lastTwoY;lastTwoY=y;
    while(Math.abs(scrollAcc)>=24){
      const amount=scrollAcc>0?1:-1;
      scrollAcc-=amount*24;scrolled=true;
      padAction('scroll',{amount:amount});
    }
    return;
  }
  if(e.touches.length!==1||cancelled)return;
  const t=e.touches[0];
  const dx=t.clientX-lastX,dy=t.clientY-lastY;
  lastX=t.clientX;lastY=t.clientY;
  const disp=Math.hypot(t.clientX-startX,t.clientY-startY);
  if(disp>10&&!holding){
    moved=true;
    if(holdTimer){clearTimeout(holdTimer);holdTimer=null;}
  }
  if(holding){dragX+=dx*2;dragY+=dy*2;return;}
  accX+=dx*2;accY+=dy*2;
  if(moved){
    const sendX=Math.trunc(accX),sendY=Math.trunc(accY);
    if(sendX||sendY){
      accX-=sendX;accY-=sendY;
      padAction('move',{dx:sendX,dy:sendY});
    }
  }
},{passive:false});
pad.addEventListener('touchend',async e=>{
  e.preventDefault();
  if(holdTimer){clearTimeout(holdTimer);holdTimer=null;}
  if(twoFinger){
    if(e.touches.length===0){
      if(!scrolled&&Date.now()-startAt<600)await padAction('right_click');
      padReset();
    }
    return;
  }
  if(e.touches.length>0||cancelled){if(e.touches.length===0)padReset();return;}
  if(holding){
    const disp=Math.hypot(lastX-startX,lastY-startY);
    if(disp>10)await padAction('drag',{dx:Math.round(dragX),dy:Math.round(dragY)});
    else await padAction('right_click');
    padReset();return;
  }
  if(!moved)await padAction('click');
  padReset();
},{passive:false});
pad.addEventListener('touchcancel',e=>{
  e.preventDefault();
  if(holdTimer){clearTimeout(holdTimer);holdTimer=null;}
  holding=false;twoFinger=false;cancelled=true;
},{passive:false});
const img=document.getElementById('screen');
let imgStart=null,imgDragged=false,imgRight=false,imgTimer=null;
function imgFraction(e){
  const r=img.getBoundingClientRect();
  return {fx:(e.clientX-r.left)/r.width,fy:(e.clientY-r.top)/r.height};
}
img.addEventListener('contextmenu',e=>e.preventDefault());
img.addEventListener('touchstart',e=>{
  if(e.touches.length!==1)return;
  const t=e.touches[0];
  imgStart={x:t.clientX,y:t.clientY};imgDragged=false;imgRight=false;
  const at=imgFraction(t);
  imgTimer=setTimeout(async()=>{
    if(imgStart&&!imgDragged){
      imgRight=true;
      const res=await api('/api/touch',
        {action:'right_click',fx:at.fx,fy:at.fy});
      if(!res.ok)say('Failed: '+(res.data.error||res.status));
    }
  },550);
},{passive:true});
img.addEventListener('touchmove',e=>{
  if(!imgStart||e.touches.length!==1)return;
  const t=e.touches[0];
  if(Math.hypot(t.clientX-imgStart.x,t.clientY-imgStart.y)>10){
    imgDragged=true;
    if(imgTimer){clearTimeout(imgTimer);imgTimer=null;}
  }
},{passive:true});
img.addEventListener('touchend',()=>{
  if(imgTimer){clearTimeout(imgTimer);imgTimer=null;}
  imgStart=null;
},{passive:true});
img.addEventListener('touchcancel',()=>{
  if(imgTimer){clearTimeout(imgTimer);imgTimer=null;}
  imgStart=null;imgDragged=true;
},{passive:true});
img.addEventListener('click',async e=>{
  if(imgDragged||imgRight){imgDragged=false;imgRight=false;return;}
  const at=imgFraction(e);
  const res=await api('/api/touch',{action:'click',fx:at.fx,fy:at.fy});
  if(!res.ok)say('Failed: '+(res.data.error||res.status));
});
refresh(); setInterval(()=>{if(paired)refresh();},2000);
</script></body></html>
"""


# ---------------------------------------------------------------------------
# Session
# ---------------------------------------------------------------------------
def _show_pairing_on_laptop(url, pin, qr_path) -> bool:
    """Ask the main window to show the pairing dialog (URL, PIN,
    QR) on the laptop screen. Returns True when a window is
    listening and the event was queued. The PIN travels only on
    this in-process display event: never in a tool result, never
    in model context, never spoken, never stored. An empty pin
    closes the dialog. Never raises."""
    try:
        from . import state_bus as _bus

        bus = _bus.get_state_bus()
        if not bus.has_subscribers(_bus.CompanionPairingShown):
            return False
        bus.emit(_bus.CompanionPairingShown(
            url=str(url or ""), pin=str(pin or ""),
            qr_path=str(qr_path or "")))
        return True
    except Exception:
        return False


class _CompanionSession:
    """One companion server; a fresh PIN and fresh tokens per start."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._lifecycle_lock = threading.Lock()
        self._generation = 0
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.pin: str | None = None
        self.pin_minted_at: float | None = None
        self.url: str | None = None
        self.port: int | None = None
        self.qr_path: str | None = None
        self.started_at: float | None = None
        self.screen_on = False
        self.screen_reason = ""
        self.files_root: Path | None = None
        self.files_root_id: tuple[int, int] | None = None
        self.tokens: dict[str, dict] = {}
        self.pin_failures: dict[str, list[float]] = {}
        self.pin_failure_total = 0
        self.locked_until: dict[str, float] = {}
        self.last_frame: bytes | None = None
        self.last_frame_at = 0.0
        self.frame_size: tuple[int, int] | None = None
        self.frame_rect: tuple[int, int, int, int] | None = None
        self.screen_logged = False  # first served frame logged once per start
        # Phase 16 (16e): the PC -> phone notify banner — one
        # latest banner, set by notify_my_phone, shown by the
        # phone page on its next /api/status poll. Text + time
        # only; it expires after _NOTIFY_TTL_S so a stale banner
        # never lingers on the phone.
        self._notify: dict | None = None
        self._notify_seq = 0

    # -- network ------------------------------------------------------
    @staticmethod
    def _lan_address() -> str | None:
        """The machine's private LAN address (UDP-connect trick: no
        traffic is sent, the socket just picks the outbound
        interface). None when there is no LAN at all."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            address = str(sock.getsockname()[0])
        except OSError:
            address = None
        finally:
            sock.close()
        try:
            if address and any(
                    ipaddress.ip_address(address) in net
                    for net in _RFC1918_NETWORKS):
                return address
        except ValueError:
            pass
        try:
            candidates = socket.gethostbyname_ex(socket.gethostname())[2]
        except OSError:
            candidates = []
        for candidate in candidates:
            try:
                if any(ipaddress.ip_address(candidate) in net
                       for net in _RFC1918_NETWORKS):
                    return str(candidate)
            except ValueError:
                continue
        return address

    @staticmethod
    def _pick_port(start: int) -> int | None:
        """First free port in [start, _PORT_SCAN_END], else None."""
        for port in range(max(1024, int(start)), _PORT_SCAN_END + 1):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
            finally:
                sock.close()
        return None

    # -- pairing ------------------------------------------------------
    def _new_pin(self) -> str:
        return "".join(secrets.choice("0123456789") for _ in range(_PIN_LENGTH))

    def _mint_pin(self) -> str:
        self.pin = self._new_pin()
        self.pin_minted_at = time.time()
        return self.pin

    def pin_expired(self) -> bool:
        if not isinstance(self.pin, str) \
                or len(self.pin) != _PIN_LENGTH \
                or not self.pin.isascii() or not self.pin.isdigit():
            return True
        minted = _finite_stamp(self.pin_minted_at)
        if minted is None:
            return True
        age = time.time() - minted
        return age < -_CLOCK_SKEW_S or age > _PIN_TTL_S

    def _pin_locked(self, ip: str) -> bool:
        if not isinstance(self.locked_until, dict):
            self.locked_until = {}
            return False
        until = _finite_stamp(self.locked_until.get(ip, 0.0))
        if until is None:
            self.locked_until.pop(ip, None)
            return False
        now = time.time()
        if until - now > _PIN_LOCKOUT_S + _CLOCK_SKEW_S:
            self.locked_until.pop(ip, None)
            return False
        return until > now

    def _record_pin_failure(self, ip: str) -> bool:
        with self._lock:
            now = time.time()
            if not isinstance(self.locked_until, dict):
                self.locked_until = {}
            if not isinstance(self.pin_failures, dict):
                self.pin_failures = {}
            for old_ip in [k for k, v in self.locked_until.items()
                           if _finite_stamp(v) is None
                           or _finite_stamp(v) <= now
                           or _finite_stamp(v) - now
                           > _PIN_LOCKOUT_S + _CLOCK_SKEW_S]:
                del self.locked_until[old_ip]
            for old_ip in list(self.pin_failures):
                stamps = self.pin_failures[old_ip]
                if not isinstance(stamps, list):
                    del self.pin_failures[old_ip]
                    continue
                clean = [t for t in stamps
                         if _finite_stamp(t) is not None
                         and -_CLOCK_SKEW_S <= now - float(t)
                         < _PIN_WINDOW_S]
                if clean:
                    self.pin_failures[old_ip] = clean
                else:
                    del self.pin_failures[old_ip]
            if ip not in self.pin_failures \
                    and len(self.pin_failures) >= 256:
                oldest_ip = min(
                    self.pin_failures,
                    key=lambda k: max(self.pin_failures[k]))
                del self.pin_failures[oldest_ip]
            failures = list(self.pin_failures.get(ip, []))
            failures.append(now)
            self.pin_failures[ip] = failures
            if len(failures) >= _PIN_LOCKOUT_AFTER:
                while ip not in self.locked_until \
                        and len(self.locked_until) >= 256:
                    earliest = min(
                        self.locked_until,
                        key=lambda k: float(self.locked_until[k]))
                    del self.locked_until[earliest]
                self.locked_until[ip] = now + _PIN_LOCKOUT_S
                self.pin_failures[ip] = []
            if not isinstance(self.pin_failure_total, int) \
                    or isinstance(self.pin_failure_total, bool) \
                    or self.pin_failure_total < 0:
                self.pin_failure_total = 0
            self.pin_failure_total += 1
            if self.pin_failure_total < _PIN_ROTATE_AFTER:
                return False
            self.pin_failure_total = 0
            if self.pin is not None:
                self._mint_pin()
            return True

    def _prune_expired_tokens(self) -> None:
        if not isinstance(self.tokens, dict):
            self.tokens = {}
            return
        now = time.time()
        for tok in [t for t, e in self.tokens.items()
                    if not isinstance(e, dict)
                    or _finite_stamp(e.get("created")) is None
                    or now - float(e["created"]) < -_CLOCK_SKEW_S
                    or now - float(e["created"]) > _SESSION_TTL_S]:
            del self.tokens[tok]

    def issue_token(self, ip: str) -> str:
        with self._lock:
            self._prune_expired_tokens()
            for old in [tok for tok, entry in self.tokens.items()
                        if entry.get("ip") == ip]:
                del self.tokens[old]
            if len(self.tokens) >= _MAX_DEVICES:
                # Evict the oldest token; a phone that was paired
                # earlier simply pairs again.
                oldest = min(self.tokens, key=lambda t: self.tokens[t]["created"])
                del self.tokens[oldest]
            token = secrets.token_urlsafe(32)
            self.tokens[token] = {"created": time.time(), "ip": ip,
                                  # Phase 16 (16e): last-seen — the
                                  # phone's last authenticated
                                  # request. "Where's my phone?"
                                  # answers from this, never a
                                  # location VYUK does not have.
                                  "last_seen": time.time()}
            return token

    def attempt_pair(self, ip: str, pin: str) -> tuple[str, str | None, tuple]:
        with self._lock:
            if self._pin_locked(ip):
                return "locked", None, ()
            if not self.is_running() or self.pin is None:
                return "not_running", None, ()
            if self.pin_expired():
                return "expired", None, ()
            well_formed = (
                isinstance(pin, str) and len(pin) == _PIN_LENGTH
                and pin.isascii() and pin.isdigit())
            if not well_formed:
                return "malformed", None, ()
            if not secrets.compare_digest(
                    pin.encode("ascii"), self.pin.encode("ascii")):
                rotated = self._record_pin_failure(ip)
                if rotated:
                    return "rotated", None, (self.url, self.pin,
                                             self.qr_path)
                return "wrong", None, ()
            token = self.issue_token(ip)
            self.pin_failures.pop(ip, None)
            self.locked_until.pop(ip, None)
            self._mint_pin()
            return "paired", token, (self.url, self.pin, self.qr_path)

    def valid_token(self, token: str | None,
                    ip: str | None = None) -> bool:
        if not isinstance(token, str) or not token:
            return False
        with self._lock:
            entry = self.tokens.get(token)
            if entry is None:
                return False
            if not isinstance(entry, dict):
                del self.tokens[token]
                return False
            now = time.time()
            created = _finite_stamp(entry.get("created"))
            if created is None \
                    or now - created < -_CLOCK_SKEW_S \
                    or now - created > _SESSION_TTL_S:
                del self.tokens[token]
                return False
            if ip and entry.get("ip") != ip:
                last_seen = entry.get("last_seen")
                changes = entry.get("ip_changes", 0)
                if not isinstance(entry.get("ip"), str) \
                        or not isinstance(last_seen, (int, float)) \
                        or isinstance(last_seen, bool) \
                        or last_seen != last_seen \
                        or last_seen in (float("inf"), float("-inf")) \
                        or not isinstance(changes, int) \
                        or isinstance(changes, bool) or changes < 0:
                    del self.tokens[token]
                    return False
                if now - float(last_seen) \
                        < _TOKEN_REBIND_SILENCE_S:
                    return False
                if changes >= _MAX_TOKEN_IP_CHANGES:
                    del self.tokens[token]
                    return False
                entry["ip"] = ip
                entry["ip_changes"] = changes + 1
            # Every authenticated request (the phone page polls
            # /api/status every 2 s) refreshes the sighting.
            entry["last_seen"] = now
            return True

    def last_seen(self) -> float | None:
        """The most recent sighting of any paired phone (epoch
        seconds), or None when no phone has been seen this start.
        A LAN sighting only — never a location."""
        with self._lock:
            self._prune_expired_tokens()
            seen = [float(e["last_seen"])
                    for e in self.tokens.values()
                    if isinstance(e, dict)
                    and _finite_stamp(e.get("last_seen")) is not None
                    and float(e["last_seen"]) > 0]
            return min(max(seen), time.time()) if seen else None

    def notify(self, text: str, token: str | None = None,
               ip: str | None = None) -> tuple[bool, str]:
        """Phase 16 (16e) Route B: set the banner the phone page
        shows on its next poll. PC -> phone on the same LAN +
        PIN + token auth — no new transport, no cloud push.
        (False, reason) when the companion is not running or the
        text is empty/too long; the banner expires after
        _NOTIFY_TTL_S. Never raises."""
        if not isinstance(text, str):
            return False, "Tell me what to show on the phone first."
        text = "".join(
            " " if ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F
            or 0xD800 <= ord(ch) <= 0xDFFF
            or (unicodedata.category(ch) == "Cf"
                and ch not in ("\u200c", "\u200d"))
            else ch for ch in text)
        text = " ".join(text.split())
        if not text:
            return False, "Tell me what to show on the phone first."
        if len(text) > _NOTIFY_MAX_CHARS:
            return False, ("That message is too long for a phone "
                           "banner (%d characters; the limit is %d)."
                           % (len(text), _NOTIFY_MAX_CHARS))
        with self._lock:
            if token is not None and not self.valid_token(token, ip):
                return False, "Not paired — enter the PIN first."
            if not self.is_running():
                return False, ("The companion is not running — start "
                               "it first, pair the phone, and the "
                               "banner will show on its page.")
            self._notify_seq += 1
            self._notify = {
                "id": "%d-%d" % (int(time.time() * 1000),
                                 self._notify_seq),
                "text": text, "at": time.time()}
            return True, text

    def pending_notify(self) -> dict | None:
        """The banner the phone page should show now, or None
        when there is none / it expired. A copy — the stored
        banner stays until it expires (the page hides a dismissed
        one locally by id)."""
        with self._lock:
            note = self._notify
            if not isinstance(note, dict):
                self._notify = None
                return None
            at = _finite_stamp(note.get("at"))
            if at is None or not isinstance(note.get("id"), str) \
                    or not note["id"] or len(note["id"]) > 64 \
                    or not isinstance(note.get("text"), str) \
                    or not note["text"] \
                    or len(note["text"]) > _NOTIFY_MAX_CHARS \
                    or any(0xD800 <= ord(ch) <= 0xDFFF
                           or (unicodedata.category(ch) == "Cf"
                               and ch not in ("\u200c", "\u200d"))
                           for ch in note["text"]):
                self._notify = None
                return None
            age = time.time() - at
            if age < -_CLOCK_SKEW_S or age > _NOTIFY_TTL_S:
                self._notify = None
                return None
            return {"id": note["id"], "text": note["text"],
                    "at": at}

    def revoke_token(self, token: str | None) -> None:
        if not isinstance(token, str) or not token:
            return
        with self._lock:
            self.tokens.pop(token, None)

    # -- lifecycle ----------------------------------------------------
    def is_running(self) -> bool:
        if self.server is None:
            return False
        thread = self.thread
        return thread is None or thread.is_alive()

    def _start_impl(self, port: int = 0, files_root: str = "") -> tuple[bool, str]:
        if isinstance(port, bool) or not isinstance(port, int) \
                or not (port == 0 or 1024 <= port <= _PORT_SCAN_END):
            return False, (
                "Give the port as 0 (first free port from "
                f"{_DEFAULT_PORT}) or a whole number from 1024 "
                f"to {_PORT_SCAN_END}.")
        if not isinstance(files_root, str):
            return False, (
                "Give files_root as a folder path, or leave "
                "it empty.")
        with self._lock:
            if self.is_running():
                return False, (
                    f"The companion is already running at {self.url}. "
                    "Stop it first (stop_companion) before starting again.")
            if self.server is not None:
                dead_server = self.server
                self._generation += 1
                self.server = None
                self.thread = None
                self.pin = None
                self.pin_minted_at = None
                self.url = None
                self.port = None
                self.qr_path = None
                self.started_at = None
                self.screen_on = False
                self.screen_reason = ""
                self.files_root = None
                self.files_root_id = None
                self.tokens = {}
                self._notify = None
                self.last_frame = None
                self.frame_size = None
                self.frame_rect = None
                try:
                    dead_server.server_close()
                except Exception:
                    pass
            address = self._lan_address()
            if address is None:
                return False, (
                    "No LAN address found — the laptop is not on a local "
                    "network, so a phone cannot reach it. Connect to Wi-Fi "
                    "first, then start the companion again.")
            try:
                if not any(ipaddress.ip_address(address) in net
                           for net in _BIND_NETWORKS):
                    return False, (
                        f"The network address ({address}) is not a private "
                        "LAN address, so the companion refuses to listen on "
                        "it. Connect to a home/office Wi-Fi network first.")
            except ValueError:
                return False, f"Could not read the LAN address ({address})."
            chosen = self._pick_port(port or _DEFAULT_PORT)
            if chosen is None:
                return False, (
                    f"No free port in {_DEFAULT_PORT}-{_PORT_SCAN_END} — "
                    "another service is using them. Free one and try again.")
            root: Path | None = None
            if str(files_root or "").strip():
                if len(files_root) > 4096 or "\x00" in files_root:
                    return False, (
                        "files_root is not a usable folder path - "
                        "file sharing stays off. Give an existing "
                        "folder, or leave files_root empty.")
                try:
                    root = Path(str(files_root)).expanduser().resolve()
                    root_is_dir = root.is_dir()
                except (OSError, RuntimeError, ValueError):
                    return False, (
                        "files_root is not a usable folder path - "
                        "file sharing stays off. Give an existing "
                        "folder, or leave files_root empty.")
                if not root_is_dir:
                    return False, (
                        f"files_root {str(files_root)!r} is not a folder "
                        "that exists — file sharing stays off. Give an "
                        "existing folder, or leave files_root empty.")
                if _is_protected(root.resolve()):
                    return False, (
                        "That folder holds credentials or private "
                        "keys, so the companion will not share it. "
                        "Give an ordinary folder, or leave "
                        "files_root empty.")
            # Screen consent, once, at start (durable denial +
            # denylist + capture policy). A denial turns the screen
            # OFF for the session; the rest still works.
            screen_on, screen_reason = True, ""
            try:
                from . import capture_guard as _cg

                allowed, why = _cg.ensure_capture_allowed("screenshot_save")
                if not allowed:
                    screen_on, screen_reason = False, why
            except Exception as e:  # noqa: BLE001 — broken guard
                screen_on, screen_reason = False, (
                    f"the capture guard could not run ({e})")
            pin = self._new_pin()
            qr_path: str | None = None
            qr_note = ""
            session = self

            server = None
            bound_port = chosen
            for candidate in range(chosen, _PORT_SCAN_END + 1):
                try:
                    server = _CompanionHTTPServer(
                        (address, candidate), _CompanionHandler)
                    bound_port = candidate
                    break
                except OSError:
                    server = None
                    continue
            if server is None:
                return False, (
                    f"Could not listen on {address} (ports {chosen}-"
                    f"{_PORT_SCAN_END} are all taken). Free one and try again.")
            chosen = bound_port
            qr_path: str | None = None
            try:
                from . import qr_encode as _qr

                data_dir = Path(_DATA_DIR)
                data_dir.mkdir(parents=True, exist_ok=True)
                qr_file = data_dir / _QR_FILENAME
                if qr_file.is_symlink():
                    qr_file.unlink()
                _qr.render_png(f"http://{address}:{chosen}/", qr_file)
                qr_path = str(qr_file)
            except Exception as e:
                qr_path = None
                qr_note = f" (the QR image could not be rendered: {e})"
            else:
                qr_note = ""
            server.session = session  # type: ignore[attr-defined]
            thread = threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.2},
                name="vyuk-companion", daemon=True)
            self.server = server
            self.thread = thread
            self.pin = pin
            self.pin_minted_at = time.time()
            self.url = f"http://{address}:{chosen}/"
            self.port = chosen
            self.qr_path = qr_path
            self.started_at = time.time()
            self.screen_on = screen_on
            self.screen_reason = screen_reason
            self.files_root = root
            try:
                root_stat = root.stat() if root else None
                self.files_root_id = (
                    (root_stat.st_dev, root_stat.st_ino)
                    if root_stat is not None else None)
            except OSError:
                self.files_root_id = None
            self.tokens = {}
            self.pin_failures = {}
            self.locked_until = {}
            self.pin_failure_total = 0
            self.last_frame = None
            self.last_frame_at = 0.0
            self.frame_size = None
            self.frame_rect = None
            self.screen_logged = False
            self._notify = None
            self._generation += 1
            thread.start()
            from . import record_family as _rf

            _rf.record_egress_quiet(
                "companion-phone", "companion-session",
                purpose="so your phone can drive this PC "
                        "on your home network")
            if screen_on:
                try:
                    from . import capture_guard as _cg

                    _cg.note_capture_started("screenshot_save")
                except Exception:  # noqa: BLE001 — indicator only
                    pass
            shown = _show_pairing_on_laptop(
                self.url, pin, qr_path)
            lines = [
                f"Companion running at {self.url}",
                ("The pairing PIN and QR code are shown in the "
                 "pairing dialog on this laptop screen - read the "
                 "PIN there and enter it on the phone. The PIN "
                 "changes every start and after each pairing, "
                 "expires after 15 minutes, and is never shown here."
                 if shown else
                 "The pairing PIN is only shown in the pairing "
                 "dialog on this laptop screen, and no VYUK "
                 "window is listening to show it - open the VYUK "
                 "window, then ask for the pairing details again. "
                 "The PIN is never shown here."),
            ]
            # Mac Phase 6 (Group C): the firewall prompt (L-M3).
            # The prompt appears when the server first listens —
            # the bind above already succeeded, and a Deny would
            # not have failed it — so the explainer rides the
            # start message once, and the fix path rides every
            # status() on darwin. The start never crashes or hangs
            # on a Deny: the server is already listening.
            firewall_note = _mac_firewall_first_start_note()
            if firewall_note:
                lines.append(firewall_note)
            if qr_path and not shown:
                lines.append(f"QR code (open to show the phone): {qr_path}")
            elif not qr_path:
                lines.append(
                    "No QR image - open the URL above in the phone browser "
                    f"by hand{qr_note}.")
            lines.append(
                "The phone can: see the screen, move/click the mouse, type, "
                "send keys, control media and volume, read/set the clipboard, "
                f"{'browse and download files under ' + str(root) if root else 'no files (files_root was empty)'}, "
                "lock/sleep/shut down (shutdown/restart need a second confirm).")
            if not screen_on:
                lines.append(f"Screen sharing is OFF: {screen_reason}")
            lines.append(
                "Stop it any time with stop_companion — the PIN and every "
                "pairing die with the server.")
            return True, "\n".join(lines)

    def _stop_impl(self) -> tuple[bool, str]:
        with self._lock:
            if self.server is None:
                return False, "The companion is not running."
            server, thread = self.server, self.thread
            url, screen_on = self.url, self.screen_on
            qr_path = self.qr_path
            self._generation += 1
            self.server = None
            self.thread = None
            self.pin = None
            self.pin_minted_at = None
            self.url = None
            self.port = None
            self.qr_path = None
            self.started_at = None
            self.screen_on = False
            self.screen_reason = ""
            self.files_root = None
            self.files_root_id = None
            self.tokens = {}
            self._notify = None
            self.last_frame = None
            self.frame_size = None
            self.frame_rect = None
        if screen_on:
            try:
                from . import capture_guard as _cg

                _cg.note_capture_ended("screenshot_save")
            except Exception:  # noqa: BLE001 — indicator only
                pass
        qr_note = ""
        if qr_path:
            try:
                Path(qr_path).unlink(missing_ok=True)
            except Exception:
                pass
            try:
                qr_left = Path(qr_path).exists()
            except Exception:
                qr_left = True
            if qr_left:
                qr_note = (" The pairing QR file could not be deleted "
                           f"({qr_path}) — delete it by hand; it holds "
                           "only the URL, not the PIN.")
        assert server is not None
        try:
            server.shutdown()
        except Exception:  # noqa: BLE001 — already down is fine
            pass
        try:
            server.server_close()
        except Exception:  # noqa: BLE001
            pass
        lingering = ""
        if thread is not None:
            thread.join(timeout=5.0)
            if thread.is_alive():
                lingering = (" The server thread is still stopping in the "
                             "background — the port is closed either way.")
        _show_pairing_on_laptop("", "", "")
        return True, f"Companion stopped (was {url}).{lingering}{qr_note}"

    def start(self, port: int = 0, files_root: str = "") -> tuple[bool, str]:
        with self._lifecycle_lock:
            return self._start_impl(port, files_root)

    def stop(self) -> tuple[bool, str]:
        with self._lifecycle_lock:
            return self._stop_impl()

    @staticmethod
    def _valid_rect(rect):
        if not isinstance(rect, (tuple, list)) or len(rect) != 4:
            return None
        values = []
        for value in rect:
            if isinstance(value, bool) \
                    or not isinstance(value, (int, float)) \
                    or value != value \
                    or value in (float("inf"), float("-inf")) \
                    or float(value) != int(value):
                return None
            values.append(int(value))
        if values[2] <= 0 or values[3] <= 0 \
                or any(abs(v) > 100000 for v in values):
            return None
        return tuple(values)

    def status(self) -> dict:
        with self._lock:
            if not self.is_running():
                return {"running": False}
            self._prune_expired_tokens()
            rect = self._valid_rect(self.frame_rect)
            size = self.frame_size
            if not (isinstance(size, (tuple, list)) and len(size) == 2
                    and all(isinstance(v, int)
                            and not isinstance(v, bool)
                            and 0 < v <= 100000
                            for v in size)):
                size = None
            started = _finite_stamp(self.started_at)
            info = {
                "running": True,
                "url": self.url if isinstance(self.url, str)
                       else None,
                "port": self.port if isinstance(self.port, int)
                        and not isinstance(self.port, bool)
                        and 1 <= self.port <= 65535 else None,
                "uptime_s": max(0, round(time.time() - started))
                            if started is not None else 0,
                "screen_on": self.screen_on is True,
                "screen_reason": _flat_echo(
                    self.screen_reason, 300)
                                 if isinstance(self.screen_reason, str)
                                 else "",
                "files_on": self.files_root is not None,
                "files_root": str(self.files_root) if self.files_root else None,
                "paired_devices": len(self.tokens),
                "max_devices": _MAX_DEVICES,
                "screen_size": ([rect[2], rect[3]]
                                if rect else
                                list(size) if size else None),
            }
            # Mac Phase 6 (Group C): a firewall Deny is invisible
            # to the app, so the fix path rides every status on
            # darwin — if the phone cannot connect, the user is
            # told where to allow VYUK instead of debugging the
            # server. Off macOS the key is absent (Windows text
            # byte-identical).
            if sys.platform == "darwin":
                info["firewall_hint"] = (
                    "If the phone cannot reach this laptop, macOS "
                    "may be blocking incoming connections — allow "
                    f"VYUK in {_MAC_FIREWALL_FIX}.")
            return info

    def pairing_info(self) -> tuple[bool, dict | str]:
        """Pairing details for the tool result: URL and QR path
        only. The PIN is shown again in the pairing dialog on
        the laptop screen and is never part of this result, so
        it cannot enter model context or be spoken."""
        with self._lock:
            if not self.is_running():
                return False, "The companion is not running - start it first."
            if self.pin_expired():
                self._mint_pin()
            shown = _show_pairing_on_laptop(
                self.url, self.pin, self.qr_path)
            return True, {
                "url": self.url,
                "qr_path": self.qr_path,
                "pin_shown_on_laptop": shown,
                "note": ("Open the URL in the phone browser (or scan "
                         "the QR code in the pairing dialog on this "
                         "laptop screen), then enter the PIN shown "
                         "in that dialog. The PIN changes every "
                         "start and after each pairing, expires "
                         "after 15 minutes, and is never shown here."
                         if shown else
                         "No VYUK window is listening to show the "
                         "pairing dialog, so the PIN cannot be "
                         "shown - open the VYUK window, then ask "
                         "for the pairing details again. The PIN "
                         "is never shown here."),
            }

    # -- screen -------------------------------------------------------
    def capture_frame(self) -> tuple[bytes | None, str | None]:
        """(jpeg_bytes, error): a fresh frame, throttled to 2/sec,
        denylist-checked per frame. None + reason when refused."""
        with self._lock:
            if self.screen_on is not True:
                reason = self.screen_reason \
                    if isinstance(self.screen_reason, str) else ""
                return None, (f"Screen sharing is off: {reason or 'not enabled'}")
            generation = self._generation
        try:
            from . import capture_guard as _cg

            block = _cg.foreground_capture_block(full_screen=True)
        except Exception:
            return None, ("Screen sharing is paused: the "
                          "sensitive-window check could not run.")
        if block:
            with self._lock:
                self.last_frame = None
                self.last_frame_at = 0.0
            return None, str(block)
        with self._lock:
            if generation != self._generation \
                    or self.screen_on is not True:
                return None, "Screen sharing is off: the companion stopped."
            now = time.time()
            frame_at = _finite_stamp(self.last_frame_at)
            age = now - frame_at if frame_at is not None else 999.0
            if (isinstance(self.last_frame, (bytes, bytearray))
                    and self.last_frame
                    and -_CLOCK_SKEW_S <= age < _SCREEN_MIN_INTERVAL_S):
                return bytes(self.last_frame), None
        try:
            from .desktop import control_system as _cs

            data, _mime, rect = _cs._capture_screen_frame(
                include_cursor=True, full_screen=True)
        except Exception as e:  # noqa: BLE001
            return None, f"Screen capture failed: {e}"
        if not isinstance(data, (bytes, bytearray, memoryview)) \
                or not data:
            return None, "Screen capture returned nothing."
        frame = bytes(data)
        size = None
        try:
            from PIL import Image
            from io import BytesIO

            with Image.open(BytesIO(frame)) as image:
                if int(image.width) > 0 and int(image.height) > 0:
                    size = (int(image.width), int(image.height))
        except Exception:  # noqa: BLE001 — size is advisory
            pass
        with self._lock:
            if generation != self._generation \
                    or self.screen_on is not True:
                return None, "Screen sharing is off: the companion stopped."
            frame_at = _finite_stamp(self.last_frame_at)
            age = time.time() - frame_at \
                if frame_at is not None else 999.0
            if (isinstance(self.last_frame, (bytes, bytearray))
                    and self.last_frame
                    and -_CLOCK_SKEW_S <= age
                    < _SCREEN_MIN_INTERVAL_S):
                return bytes(self.last_frame), None
            self.last_frame = frame
            self.last_frame_at = time.time()
            if size is not None:
                self.frame_size = size
            self.frame_rect = self._valid_rect(rect)
            return self.last_frame, None

_SESSION = _CompanionSession()


def get_session() -> _CompanionSession:
    return _SESSION


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Funnel routing (GAPS-9, flaw #1)
#
# Every phone action that has a funnel tool goes through
# ToolRegistry.execute — the same funnel every other caller uses —
# never the desktop function directly. A missing funnel refuses;
# there is no direct-call fallback, ever.
# ---------------------------------------------------------------------------
_request_guard = threading.local()


def _bounded_result_text(value, cap: int = 8000) -> str:
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray, memoryview)):
        text = bytes(value).decode("utf-8", "replace")
    elif isinstance(value, str):
        text = value
    elif isinstance(value, bool) or isinstance(value, (int, float)):
        text = str(value)
    else:
        text = "Done."
    text = "".join(
        ch if ch.isprintable() or ch in "\n\t" else " "
        for ch in text)
    if len(text) > cap:
        text = text[:cap] + " [truncated]"
    return text


def _funnel_call(name: str, args: dict) -> tuple[dict, int]:
    """Run one funnel tool; translate the funnel's dict into the
    phone's {"result": ...} / {"error": ...} shape.

    Returns (payload, http_status). The funnel's own stages do the
    work: schema validation, permission, folder scope, the confirm
    gate (a confirm-gated tool pops the desktop confirmation and
    this HTTP thread waits up to 60 s for the owner's answer),
    the money guard, the ledger and the receipt. An error dict from
    the funnel becomes a 400 with the funnel's own message, so the
    phone shows the honest reason ("needs the user's OK in VYUK's
    window first — it wasn't given, so nothing was run") instead
    of a success.
    """
    guard = getattr(_request_guard, "check", None)
    if guard is not None:
        try:
            allowed = guard()
        except Exception:
            allowed = False
        if allowed is not True:
            return {"error": "Not paired — enter the PIN first."}, 401
    try:
        from .funnel.tools_registry import tools as _tools
    except Exception as e:  # noqa: BLE001 — no funnel, no action
        return {"error": f"The tool funnel is unavailable ({e}) — nothing was run."}, 503
    try:
        result = _tools.execute(name, dict(args))
    except Exception as e:  # noqa: BLE001 — a broken funnel denies
        return {"error": f"The tool funnel failed ({e}) — nothing was run."}, 503
    if not isinstance(result, dict):
        if isinstance(result, (str, int, float)) \
                and not isinstance(result, bool):
            return {"result": _bounded_result_text(result)}, 200
        return {"error": "The tool answered in a way the phone "
                         "could not read."}, 503
    if result.get("status") == "success":
        return {"result": _bounded_result_text(
            result.get("result", ""))}, 200
    message = _bounded_result_text(
        result.get("message") or result.get("result")
        or "The tool refused — nothing was run.", cap=2000)
    return {"error": message}, 400


def _split_header_params(value: str) -> list[str]:
    parts = []
    current = []
    quoted = False
    escaped = False
    for ch in value:
        if escaped:
            current.append(ch)
            escaped = False
        elif ch == "\\" and quoted:
            current.append(ch)
            escaped = True
        elif ch == '"':
            current.append(ch)
            quoted = not quoted
        elif ch == ";" and not quoted:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return parts


def _header_params(value: str) -> dict:
    params = {}
    for piece in _split_header_params(value)[1:]:
        if "=" not in piece:
            continue
        key, raw = piece.split("=", 1)
        key = key.strip().lower()
        raw = raw.strip()
        if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
            raw = raw[1:-1].replace('\\"', '"').replace(
                "\\\\", "\\")
        if key and key not in params:
            params[key] = raw
    return params


def _parse_multipart_files(body: bytes, boundary: str):
    if not isinstance(body, (bytes, bytearray)) \
            or not isinstance(boundary, str) or not boundary:
        return []
    body = bytes(body)
    marker = ("--" + boundary).encode()
    segments = body.split(marker)
    if not any(part in (b"--", b"--\r\n", b"--\n")
               or part.startswith((b"--\r\n", b"--\n"))
               for part in segments[1:]):
        return []
    found = []
    for part in segments:
        if not part or part in (b"--", b"--\r\n", b"\r\n"):
            continue
        head, sep, data = part.partition(b"\r\n\r\n")
        if not sep:
            continue
        headers = head.decode("utf-8", "replace")
        disposition = ""
        for line in headers.splitlines():
            if line.lower().startswith("content-disposition:"):
                disposition = line.split(":", 1)[1]
                break
        params = _header_params("form-data;" + disposition)
        if params.get("name") != "file" \
                or not isinstance(params.get("filename"), str):
            continue
        if data.endswith(b"\r\n"):
            data = data[:-2]
        found.append((params["filename"], data))
    return found


def _parse_multipart_file(body: bytes, boundary: str):
    found = _parse_multipart_files(body, boundary)
    if len(found) != 1:
        return None, None
    return found[0]


def _flat_echo(value, cap: int = 40) -> str:
    text = "".join(
        ch if ch.isprintable() else " " for ch in str(value))
    text = " ".join(text.split())
    if len(text) > cap:
        text = text[:cap] + "..."
    return text


class _BodyTooLarge(Exception):
    pass


def _is_protected(path) -> bool:
    try:
        from .funnel.tools_gate_paths import _is_protected_path

        return bool(_is_protected_path(str(path)))
    except Exception:
        return True


def _client_allowed(ip: str) -> bool:
    try:
        address = ipaddress.ip_address(str(ip or "").strip())
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) \
            and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return any(address in net for net in _CLIENT_NETWORKS)


def _string_field(body: dict, name: str) -> str | None:
    value = body.get(name)
    return value if isinstance(value, str) else None


def _finite_number(value) -> float | None:
    return _finite_stamp(value)


class _CompanionHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, *args, **kwargs):
        self._slots = threading.BoundedSemaphore(_MAX_CONNECTIONS)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                request.close()
            except OSError:
                pass
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def _audit(name: str, status: str) -> None:
    """One activity-log line through the funnel's own sink, for the
    two server-side actions that have no funnel tool (screen, files).
    Never raises, never breaks the request — logging is a trail,
    not a gate.
    """
    try:
        from .funnel.tools_registry import tools as _tools

        _tools._log_activity(name, status)
    except Exception:  # noqa: BLE001 — logging must never break a request
        pass


class _CompanionHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "VYUK"
    sys_version = ""
    timeout = 30
    _body_consumed = False

    def _close_if_body_unread(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            length = 1
        if length > 0 and not getattr(self, "_body_consumed", False):
            self.close_connection = True

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        try:
            self._send_json({"error": "Request refused."}, int(code))
        except Exception:
            pass

    def _method_refused(self):
        self.close_connection = True
        self._send_json({"error": "Method not allowed."}, 405)

    do_HEAD = _method_refused
    do_PUT = _method_refused
    do_DELETE = _method_refused
    do_PATCH = _method_refused
    do_OPTIONS = _method_refused

    def _request_refusal(self):
        if not _client_allowed(self._client_ip()):
            return "The companion only answers on the local network."
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) > 1 or self.headers.get("Transfer-Encoding"):
            return "Malformed request headers."
        if lengths:
            try:
                if int(lengths[0]) < 0:
                    return "Malformed request headers."
            except ValueError:
                return "Malformed request headers."
        host = (self.headers.get("Host") or "").strip().lower()
        if host:
            name = host.rsplit(":", 1)[0].strip("[]").rstrip(".")
            try:
                ipaddress.ip_address(name)
                literal = True
            except ValueError:
                literal = False
            if (not literal and "." in name and name != "localhost"
                    and not name.endswith(".local")):
                return "Unknown host."
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            from urllib.parse import urlsplit
            parts = urlsplit(origin)
            origin_host = (parts.netloc or "").lower()
            if parts.scheme.lower() != "http" \
                    or not host or origin_host != host:
                return "Cross-origin request refused."
        fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if fetch_site in ("cross-site", "same-site"):
            return "Cross-origin request refused."
        return None

    def log_message(self, *args) -> None:  # noqa: N802 - silence
        return

    # -- helpers ------------------------------------------------------
    @property
    def session(self) -> _CompanionSession:
        return self.server.session  # type: ignore[attr-defined]

    def _send_json(self, data: dict, status: int = 200,
                   headers: dict | None = None) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, text: str, status: int = 200,
                   content_type: str = "text/plain") -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            return None
        if length < 0 or length > _MAX_BODY_BYTES:
            self.close_connection = True
            raise _BodyTooLarge()
        if length == 0:
            return None
        self._body_consumed = True
        try:
            raw = self.rfile.read(length)
            if len(raw) < length:
                self.close_connection = True
                return None

            def no_duplicates(pairs):
                obj = {}
                for key, value in pairs:
                    if key in obj:
                        raise ValueError("duplicate key")
                    obj[key] = value
                return obj

            parsed = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=no_duplicates)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(parsed, dict):
            return None
        stack = [parsed]
        while stack:
            item = stack.pop()
            if isinstance(item, str):
                if any(0xD800 <= ord(ch) <= 0xDFFF for ch in item):
                    return None
            elif isinstance(item, dict):
                stack.extend(item.keys())
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
        return parsed

    def _client_ip(self) -> str:
        address = getattr(self, "client_address", None)
        return str(address[0]) if address else "?"

    def _session_token(self) -> str | None:
        cookie = SimpleCookie(self.headers.get("Cookie") or "")
        morsel = cookie.get(_COOKIE_NAME)
        return morsel.value if morsel is not None else None

    def _require_session(self) -> str | None:
        """The valid session token, or None (with a 401 sent)."""
        token = self._session_token()
        ip = self._client_ip()
        if self.session.valid_token(token, ip):
            session = self.session
            _request_guard.check = (
                lambda: session.valid_token(token, ip))
            return token
        self._send_json({"error": "Not paired — enter the PIN first."}, 401)
        return None

    # -- routing ------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        _request_guard.check = None
        self._body_consumed = False
        try:
            refusal = self._request_refusal()
            if refusal:
                self.close_connection = True
                self._send_json({"error": refusal}, 403)
                return
            if int(self.headers.get("Content-Length") or 0) > 0:
                self.close_connection = True
            route = self.path.split("?", 1)[0]
            if route == "/":
                self._send_text(_PHONE_HTML, 200, "text/html")
            elif route == "/screen.jpg":
                self._get_screen()
            elif route == "/api/status":
                self._get_status()
            elif route == "/api/clipboard":
                self._get_clipboard()
            elif route == "/api/files/download":
                self._download_file()
            elif route == "/api/files":
                self._list_files()
            else:
                self._send_json({"error": "Unknown path."}, 404)
        except _BodyTooLarge:
            self.close_connection = True
            try:
                self._send_json(
                    {"error": "That request is too large - "
                              "nothing was done."}, 413)
            except Exception:
                pass
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001 — never leak a stack
            try:
                self._send_json(
                    {"error": "Companion error. "
                              + plain_error_text(e)}, 500)
            except Exception:  # noqa: BLE001
                pass
        finally:
            self._close_if_body_unread()

    def do_POST(self) -> None:  # noqa: N802
        _request_guard.check = None
        self._body_consumed = False
        try:
            refusal = self._request_refusal()
            if refusal:
                self.close_connection = True
                self._send_json({"error": refusal}, 403)
                return
            route = self.path.split("?", 1)[0]
            if route == "/api/pair":
                self._post_pair()
            elif route == "/api/unpair":
                self._post_unpair()
            elif route == "/api/touch":
                self._post_touch()
            elif route == "/api/type":
                self._post_type()
            elif route == "/api/key":
                self._post_key()
            elif route == "/api/media":
                self._post_media()
            elif route == "/api/files/upload":
                self._upload_file()
            elif route == "/api/clipboard":
                self._post_clipboard()
            elif route == "/api/notify":
                self._post_notify()
            elif route == "/api/power":
                self._post_power()
            else:
                self._send_json({"error": "Unknown path."}, 404)
        except _BodyTooLarge:
            self.close_connection = True
            try:
                self._send_json(
                    {"error": "That request is too large - "
                              "nothing was done."}, 413)
            except Exception:
                pass
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001
            try:
                self._send_json(
                    {"error": "Companion error. "
                              + plain_error_text(e)}, 500)
            except Exception:  # noqa: BLE001
                pass
        finally:
            self._close_if_body_unread()

    # -- endpoints ----------------------------------------------------
    def _post_pair(self) -> None:
        session = self.session
        ip = self._client_ip()
        body = self._read_json()
        raw_pin = (body or {}).get("pin")
        pin = raw_pin.strip() if isinstance(raw_pin, str) else ""
        outcome, token, snapshot = session.attempt_pair(ip, pin)
        if outcome == "locked":
            self.close_connection = True
            self._send_json(
                {"error": "Too many wrong PINs — try again in a minute."}, 429)
            return
        if outcome == "not_running":
            self._send_json({"error": "The companion is not running."}, 503)
            return
        if outcome == "expired":
            self._send_json(
                {"error": "That PIN has expired - ask VYUK for "
                          "the pairing details again and read "
                          "the new PIN on the laptop screen."},
                401)
            return
        if outcome == "rotated":
            _show_pairing_on_laptop(snapshot[0], snapshot[1], snapshot[2])
            self._send_json(
                {"error": "Wrong PIN. Too many wrong tries, so "
                          "the PIN has changed - read the new "
                          "PIN on the laptop screen."}, 401)
            return
        if outcome == "malformed":
            self._send_json(
                {"error": "Enter the 6-digit PIN shown on the "
                          "laptop screen."}, 400)
            return
        if outcome == "wrong":
            self._send_json({"error": "Wrong PIN."}, 401)
            return
        if not session.valid_token(token, ip):
            self._send_json(
                {"error": "The companion stopped - pairing did "
                          "not complete."}, 503)
            return
        if snapshot:
            _show_pairing_on_laptop(snapshot[0], snapshot[1], snapshot[2])
        headers = {
            "Set-Cookie": (
                f"{_COOKIE_NAME}={token}; HttpOnly; Path=/; "
                f"Max-Age={_SESSION_TTL_S}; SameSite=Strict")
        }
        self._send_json({"paired": True}, 200, headers)

    def _post_unpair(self) -> None:
        token = self._require_session()
        if token is None:
            return
        self.session.revoke_token(token)
        headers = {"Set-Cookie": f"{_COOKIE_NAME}=; HttpOnly; Path=/; Max-Age=0"}
        self._send_json({"unpaired": True}, 200, headers)

    def _get_status(self) -> None:
        token = self._require_session()
        if token is None:
            return
        payload = self.session.status()
        payload.pop("files_root", None)
        # Phase 16 (16e) Route B: the notify banner rides the
        # status payload the phone page already polls every 2 s —
        # no new transport, no cloud push. Only while fresh; the
        # page dismisses a shown banner locally by id.
        note = self.session.pending_notify()
        if note is not None:
            payload["notify"] = note
        if not self.session.valid_token(token, self._client_ip()):
            self._send_json(
                {"error": "Not paired — enter the PIN first."}, 401)
            return
        self._send_json(payload)

    def _get_screen(self) -> None:
        token = self._require_session()
        if token is None:
            return
        frame, error = self.session.capture_frame()
        if frame is None:
            self._send_json({"error": error or "Screen unavailable."}, 403)
            return
        if not self.session.valid_token(token, self._client_ip()):
            self._send_json(
                {"error": "Not paired — enter the PIN first."}, 401)
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(frame)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(frame)
        # The screen has no funnel tool (take_screenshot pushes bytes
        # to the frame sink and cannot return a JPEG to the phone),
        # so the trail for it is one activity-log line: the first
        # frame served in this session. The consent for sharing it
        # is already recorded — start_companion is a funnel call,
        # and the capture guard applies per frame.
        with self.session._lock:
            if not self.session.screen_logged:
                self.session.screen_logged = True
                _audit("companion_screen",
                       "first frame served to a paired phone")

    def _frame_rect(self) -> tuple[int, int, int, int] | None:
        session = self.session
        rect = _CompanionSession._valid_rect(getattr(session, "frame_rect", None))
        if rect:
            return rect
        try:
            from .desktop import cursor_geometry as _cg

            bounds = _cg._virtual_bounds()
        except Exception:  # noqa: BLE001
            bounds = None
        bounds = _CompanionSession._valid_rect(
            (bounds[0], bounds[1],
             bounds[2] - bounds[0] + 1,
             bounds[3] - bounds[1] + 1)
            if isinstance(bounds, (tuple, list)) and len(bounds) == 4
            and all(isinstance(v, (int, float))
                    and not isinstance(v, bool)
                    and v == v
                    and v not in (float("inf"), float("-inf"))
                    for v in bounds) else None)
        if bounds is not None:
            return bounds
        frame, _error = session.capture_frame()
        rect = _CompanionSession._valid_rect(getattr(session, "frame_rect", None))
        if frame is not None and rect:
            return rect
        return None

    @staticmethod
    def _fraction_point(rect, fx, fy) -> tuple[int, int]:
        x = rect[0] + max(0, min(int(round(fx * (rect[2] - 1))),
                                 rect[2] - 1))
        y = rect[1] + max(0, min(int(round(fy * (rect[3] - 1))),
                                 rect[3] - 1))
        return x, y

    def _cursor_position(self):
        try:
            from .desktop import cursor_input as _ci

            return _ci._read_cursor_position(), None
        except Exception as e:
            return None, e

    def _post_touch(self) -> None:
        if self._require_session() is None:
            return
        body = self._read_json() or {}
        raw_action = _string_field(body, "action")
        action = (raw_action or "").strip().lower()
        if action not in ("move", "click", "double_click",
                          "right_click", "scroll", "drag"):
            self._send_json(
                {"error": f"Unknown touch action: {_flat_echo(action)!r}."}, 400)
            return
        has_rel = "dx" in body or "dy" in body
        has_abs = "fx" in body or "fy" in body
        if has_rel and has_abs:
            self._send_json(
                {"error": "Give either dx/dy or fx/fy, not both - "
                          "nothing was done."}, 400)
            return
        if has_abs and ("fx" not in body or "fy" not in body):
            self._send_json(
                {"error": "fx and fy must be given together, each "
                          "a number 0..1."}, 400)
            return
        dx = dy = 0
        if has_rel:
            raw_dx = _finite_number(body.get("dx", 0))
            raw_dy = _finite_number(body.get("dy", 0))
            if raw_dx is None or raw_dy is None \
                    or raw_dx != int(raw_dx) or raw_dy != int(raw_dy):
                self._send_json(
                    {"error": "dx/dy must be whole numbers."}, 400)
                return
            if not -10000 <= raw_dx <= 10000 \
                    or not -10000 <= raw_dy <= 10000:
                self._send_json(
                    {"error": "dx/dy must be whole numbers "
                              "from -10000 to 10000."}, 400)
                return
            dx = int(raw_dx)
            dy = int(raw_dy)
        fx = fy = None
        if has_abs:
            fx = _finite_number(body.get("fx"))
            fy = _finite_number(body.get("fy"))
            if fx is None or fy is None or not 0.0 <= fx <= 1.0 \
                    or not 0.0 <= fy <= 1.0:
                self._send_json(
                    {"error": "fx/fy must be numbers 0..1."}, 400)
                return
        if action == "scroll":
            if has_rel:
                self._send_json(
                    {"error": "Scroll takes an amount, not dx/dy - "
                              "nothing was done."}, 400)
                return
            raw_amount = _finite_number(body.get("amount", 3))
            if raw_amount is None or raw_amount != int(raw_amount) \
                    or int(raw_amount) == 0:
                self._send_json(
                    {"error": "Scroll amount must be a whole number "
                              "from -20 to 20, not 0 (positive "
                              "scrolls up)."}, 400)
                return
            if not -20 <= raw_amount <= 20:
                self._send_json(
                    {"error": "Scroll amount must be a whole number "
                              "from -20 to 20, not 0 (positive "
                              "scrolls up)."}, 400)
                return
            amount = int(raw_amount)
            args = {"action": "scroll", "amount": amount}
            if has_abs:
                rect = self._frame_rect()
                if rect is None:
                    self._send_json(
                        {"error": "Screen size is unknown - the "
                                  "screen could not be read, so "
                                  "the scroll has nowhere to "
                                  "land."}, 503)
                    return
                args["x"], args["y"] = self._fraction_point(
                    rect, fx, fy)
            payload, status = _funnel_call("mouse_control", args)
            self._send_json(payload, status)
            return
        if action in ("move", "drag") and not has_rel and not has_abs:
            self._send_json(
                {"error": f"{action.capitalize()} needs dx/dy or "
                          "fx/fy - nothing was done."}, 400)
            return
        if has_abs:
            rect = self._frame_rect()
            if rect is None:
                self._send_json(
                    {"error": "Screen size is unknown - the screen "
                              "could not be read, so a tap has "
                              "nowhere to land."}, 503)
                return
            x, y = self._fraction_point(rect, fx, fy)
        else:
            pos, error = self._cursor_position()
            if not (isinstance(pos, (tuple, list)) and len(pos) == 2
                    and all(_finite_number(v) is not None
                            and float(v) == int(float(v))
                            for v in pos)):
                detail = (" " + plain_error_text(error)) if error else ""
                self._send_json(
                    {"error": "Could not read the cursor position "
                              "on this system." + detail}, 503)
                return
            x = int(pos[0]) + dx
            y = int(pos[1]) + dy
        if action == "drag":
            payload, status = _funnel_call(
                "cursor_control",
                {"action": "drag", "x": x, "y": y,
                 "coords": "pixels"})
        else:
            payload, status = _funnel_call(
                "mouse_control", {"action": action, "x": x, "y": y})
        self._send_json(payload, status)

    def _post_type(self) -> None:
        if self._require_session() is None:
            return
        body = self._read_json() or {}
        text = _string_field(body, "text")
        if text is None:
            self._send_json(
                {"error": "Text must be given as text."}, 400)
            return
        if not text:
            self._send_json({"error": "Nothing to type."}, 400)
            return
        if len(text) > _TYPE_MAX_CHARS:
            self._send_json(
                {"error": f"Text is {len(text)} characters — the limit is "
                          f"{_TYPE_MAX_CHARS} per send."}, 400)
            return
        payload, status = _funnel_call("type_text", {"text": text})
        self._send_json(payload, status)

    def _post_key(self) -> None:
        if self._require_session() is None:
            return
        body = self._read_json() or {}
        raw_keys = _string_field(body, "keys")
        keys = (raw_keys or "").strip()
        if raw_keys is None:
            self._send_json(
                {"error": "Keys must be given as text, like "
                          "'ctrl+c'."}, 400)
            return
        if not keys:
            self._send_json({"error": "No keys given."}, 400)
            return
        if len(keys) > _KEYS_MAX_CHARS or any(
                ord(ch) < 32 for ch in keys):
            self._send_json(
                {"error": "Keys must be one short combination, "
                          "like 'ctrl+c'."}, 400)
            return
        payload, status = _funnel_call("press_hotkey", {"keys": keys})
        self._send_json(payload, status)

    def _post_media(self) -> None:
        if self._require_session() is None:
            return
        body = self._read_json() or {}
        if "percent" in body and "action" in body:
            self._send_json(
                {"error": "Give either a media action or a "
                          "volume percent, not both - nothing "
                          "was done."}, 400)
            return
        if "percent" in body:
            raw_percent = _finite_number(body.get("percent"))
            if raw_percent is None:
                self._send_json({"error": "percent must be a number 0..100."}, 400)
                return
            if raw_percent != int(raw_percent) \
                    or not 0 <= raw_percent <= 100:
                self._send_json(
                    {"error": "percent must be a whole number 0..100."},
                    400)
                return
            percent = int(raw_percent)
            payload, status = _funnel_call(
                "set_volume_level", {"percent": percent})
            self._send_json(payload, status)
            return
        raw_action = _string_field(body, "action")
        action = (raw_action or "").strip().lower()
        if action not in ("play_pause", "next", "previous", "stop"):
            self._send_json({"error": f"Unknown media action: {_flat_echo(action)!r}."}, 400)
            return
        payload, status = _funnel_call("media_control", {"action": action})
        self._send_json(payload, status)

    def _get_clipboard(self) -> None:
        if self._require_session() is None:
            return
        # The funnel's read_clipboard describes the clipboard
        # (truncated with the total stated, secret-looking values
        # masked) — the phone shows that description, the same one
        # VYUK gives in chat, instead of the raw text.
        payload, status = _funnel_call("read_clipboard", {})
        if status != 200:
            self._send_json(payload, status)
            return
        text = str(payload.get("result") or "")
        shown = text[:_CLIPBOARD_READ_MAX]
        note = "" if len(text) <= _CLIPBOARD_READ_MAX else (
            f"Showing the first {_CLIPBOARD_READ_MAX} of {len(text)} characters.")
        self._send_json({"text": shown, "note": note})

    def _post_clipboard(self) -> None:
        if self._require_session() is None:
            return
        body = self._read_json() or {}
        text = _string_field(body, "text")
        if text is None:
            self._send_json(
                {"error": "Clipboard text must be given as text."},
                400)
            return
        if len(text) > _CLIPBOARD_WRITE_MAX:
            self._send_json(
                {"error": f"Text is {len(text)} characters — the limit is "
                          f"{_CLIPBOARD_WRITE_MAX}."}, 400)
            return
        payload, status = _funnel_call("write_clipboard", {"text": text})
        self._send_json(payload, status)

    def _resolve_file(self, rel: str) -> tuple[Path | None, str | None]:
        """(path under files_root, error): no traversal, ever."""
        root = self.session.files_root
        if root is None:
            return None, "File sharing is off — start_companion was given no files_root."
        if not isinstance(rel, str) or len(rel) > 4096:
            return None, "That path is not usable - refused."
        root_id = getattr(self.session, "files_root_id", None)
        if root_id is not None:
            try:
                current = root.resolve().stat()
            except OSError:
                return None, ("The shared folder is no longer "
                              "there - refused.")
            if (current.st_dev, current.st_ino) != tuple(root_id):
                return None, ("The shared folder changed since "
                              "the companion started - refused. "
                              "Restart the companion to share "
                              "the new folder.")
        rel = rel.lstrip("/").lstrip("\\")
        if not rel:
            return root, None
        for segment in rel.replace("\\", "/").split("/"):
            stem = segment.split(".", 1)[0].upper()
            if (segment in (".", "..")
                    or ":" in segment
                    or segment != segment.rstrip(". ")
                    or stem in ("CON", "PRN", "AUX", "NUL")
                    or (len(stem) == 4 and stem[:3] in ("COM", "LPT")
                        and stem[3].isdigit())):
                if segment == "..":
                    return None, ("That path escapes the shared "
                                  "folder — refused.")
                if segment in ("", "."):
                    continue
                return None, "That path is not usable - refused."
        try:
            resolved_root = root.resolve()
            walked = resolved_root
            for segment in rel.replace("\\", "/").split("/"):
                if segment in ("", "."):
                    continue
                walked = walked / segment
                if walked.is_symlink():
                    return None, ("That path is a link - refused. "
                                  "Share the real folder or file "
                                  "instead.")
            candidate = (root / rel).resolve()
            candidate.relative_to(resolved_root)
            walked = resolved_root
            for segment in candidate.relative_to(
                    resolved_root).parts:
                walked = walked / segment
                if walked.is_symlink():
                    return None, ("That path is a link - refused. "
                                  "Share the real folder or file "
                                  "instead.")
        except (ValueError, OSError):
            return None, "That path escapes the shared folder — refused."
        if candidate != root.resolve() and _is_protected(candidate):
            return None, ("That path holds credentials or private "
                          "keys — refused.")
        return candidate, None

    def _list_files(self) -> None:
        token = self._require_session()
        if token is None:
            return
        from urllib.parse import parse_qs, urlparse

        query = parse_qs(urlparse(self.path).query)
        if len(query.get("path") or []) > 1:
            self._send_json(
                {"error": "Give one path, not several - "
                          "nothing was listed."}, 400)
            return
        rel = (query.get("path") or [""])[0]
        path, error = self._resolve_file(rel)
        if error or path is None:
            self._send_json({"error": error or "No shared folder."}, 403)
            return
        if not path.is_dir():
            self._send_json({"error": "That path is not a folder."}, 400)
            return
        root = self.session.files_root
        assert root is not None
        entries = []
        truncated = False
        try:
            children = []
            for child in path.iterdir():
                children.append(child)
                if len(children) > _LIST_SCAN_MAX:
                    truncated = True
                    break
            for child in sorted(children, key=lambda p: p.name.lower()):
                try:
                    if child.is_symlink():
                        continue
                    resolved_child = child.resolve()
                    resolved_child.relative_to(root.resolve())
                    if _is_protected(resolved_child):
                        continue
                    try:
                        child.name.encode("utf-8")
                        str(resolved_child.relative_to(
                            root.resolve())).encode("utf-8")
                    except UnicodeEncodeError:
                        truncated = True
                        continue
                    child_stat = child.stat()
                    if not (stat.S_ISDIR(child_stat.st_mode)
                            or stat.S_ISREG(child_stat.st_mode)):
                        continue
                    if len(entries) >= _LIST_ENTRIES_MAX:
                        truncated = True
                        break
                    entries.append({
                        "name": child.name,
                        "kind": "dir" if stat.S_ISDIR(
                            child_stat.st_mode) else "file",
                        "size": child_stat.st_size if stat.S_ISREG(
                            child_stat.st_mode) else 0,
                        "path": str(resolved_child.relative_to(root.resolve())),
                    })
                except (OSError, ValueError):
                    continue
        except OSError as e:
            self._send_json(
                {"error": "Could not list the folder. "
                          + plain_error_text(e)}, 500)
            return
        parent = None
        resolved_root = root.resolve()
        if path.resolve() != resolved_root:
            try:
                parent = str(path.resolve().parent.relative_to(
                    resolved_root))
            except ValueError:
                parent = "" 
        # No funnel tool serves a local file to a phone, so the trail
        # for it is one activity-log line per listing, under the
        # owner's explicit per-start files_root grant.
        _audit("companion_files",
               f"listed {_flat_echo(rel or '/', 120)} "
               f"({len(entries)} entries)")
        if not self.session.valid_token(token, self._client_ip()):
            self._send_json(
                {"error": "Not paired — enter the PIN first."}, 401)
            return
        self._send_json({"path": rel, "parent": parent,
                         "entries": entries, "truncated": truncated})

    def _download_file(self) -> None:
        token = self._require_session()
        if token is None:
            return
        from urllib.parse import parse_qs, urlparse

        query = parse_qs(urlparse(self.path).query)
        if len(query.get("path") or []) > 1:
            self._send_json(
                {"error": "Give one path, not several - "
                          "nothing was sent."}, 400)
            return
        rel = (query.get("path") or [""])[0]
        path, error = self._resolve_file(rel)
        if error or path is None:
            self._send_json({"error": error or "No shared folder."}, 403)
            return
        try:
            fd = os.open(
                path,
                os.O_RDONLY | getattr(os, "O_BINARY", 0)
                | getattr(os, "O_NONBLOCK", 0)
                | getattr(os, "O_NOFOLLOW", 0))
        except (FileNotFoundError, NotADirectoryError,
                IsADirectoryError):
            self._send_json({"error": "That path is not a file."}, 400)
            return
        except OSError as e:
            self._send_json(
                {"error": "Could not read the file. "
                          + plain_error_text(e)}, 500)
            return
        try:
            file_stat = os.fstat(fd)
            if not stat.S_ISREG(file_stat.st_mode):
                os.close(fd)
                self._send_json(
                    {"error": "That path is not a file."}, 400)
                return
            size = file_stat.st_size
            if size > _FILE_DOWNLOAD_MAX_BYTES:
                os.close(fd)
                self._send_json(
                    {"error": f"That file is {size} bytes — the download cap is "
                              f"{_FILE_DOWNLOAD_MAX_BYTES}."}, 403)
                return
            with os.fdopen(fd, "rb") as handle:
                data = handle.read(_FILE_DOWNLOAD_MAX_BYTES + 1)
        except OSError as e:
            self._send_json(
                {"error": "Could not read the file. "
                          + plain_error_text(e)}, 500)
            return
        if len(data) > _FILE_DOWNLOAD_MAX_BYTES:
            self._send_json(
                {"error": "That file grew past the download cap "
                          f"of {_FILE_DOWNLOAD_MAX_BYTES} bytes."}, 403)
            return
        size = len(data)
        if not self.session.valid_token(token, self._client_ip()):
            self._send_json(
                {"error": "Not paired — enter the PIN first."}, 401)
            return
        from urllib.parse import quote_from_bytes as _quote_bytes

        safe_name = "".join(
            ch if ch.isascii() and ch.isprintable()
            and ch not in '"\\' else "_"
            for ch in path.name) or "download"
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header(
            "Content-Disposition",
            f'attachment; filename="{safe_name}"; '
            "filename*=UTF-8''" + _quote_bytes(
                path.name.encode("utf-8", "surrogateescape"),
                safe=""))
        self.end_headers()
        written = self.wfile.write(data)
        if written is not None and written < len(data):
            self.close_connection = True
            return
        _audit("companion_files",
               f"downloaded {_flat_echo(rel, 120)} ({size} bytes)")

    def _upload_file(self) -> None:
        """Phase 19 item 11 (D3): POST /api/files/upload — the mirror
        of download. Paired session only, same files_root grant, same
        50 MB cap, same audit line. multipart/form-data with one file
        part (name="file"). The uploaded file lands under files_root
        and becomes the laptop's current-file context, announced by
        voice. Uploads outside the root, above the cap, from an
        unpaired phone, or with a hostile filename are refused."""
        token = self._require_session()
        if token is None:
            return
        content_type = self.headers.get("Content-Type") or ""
        if content_type.split(";", 1)[0].strip().lower() \
                != "multipart/form-data":
            self._send_json(
                {"error": "Upload needs multipart/form-data with a "
                          "file part."}, 400)
            return
        boundary = None
        boundary_count = 0
        for piece in _split_header_params(content_type)[1:]:
            if "=" not in piece:
                continue
            key, raw = piece.split("=", 1)
            if key.strip().lower() != "boundary":
                continue
            boundary_count += 1
            boundary = raw.strip()
            if len(boundary) >= 2 and boundary[0] == '"' \
                    and boundary[-1] == '"':
                boundary = boundary[1:-1]
        if not boundary or boundary_count != 1 \
                or len(boundary) > 70 \
                or any(ord(ch) < 33 or ord(ch) > 126
                       for ch in boundary):
            self._send_json({"error": "No usable multipart boundary."}, 400)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        # Refuse an over-cap body before storing it: read at most
        # cap+1 bytes, then stop — the extra byte proves the excess.
        if length <= 0 or length > _FILE_UPLOAD_MAX_BYTES + 1024 * 1024:
            self.close_connection = True
            self._send_json(
                {"error": f"That upload is too large — the cap is "
                          f"{_FILE_UPLOAD_MAX_BYTES} bytes."}, 403)
            return
        self._body_consumed = True
        body = self.rfile.read(length)
        if len(body) < length:
            self.close_connection = True
            self._send_json(
                {"error": "That upload arrived incomplete - "
                          "nothing was saved. Try again."}, 400)
            return
        parts = _parse_multipart_files(body, boundary)
        if not parts:
            self._send_json({"error": "No file part found in the "
                                      "upload."}, 400)
            return
        if len(parts) > 1:
            self._send_json(
                {"error": f"That upload carried {len(parts)} "
                          "files - send one at a time; nothing "
                          "was saved."}, 400)
            return
        filename, data = parts[0]
        if not data:
            self._send_json(
                {"error": "That file is empty - nothing was saved."},
                400)
            return
        if len(data) > _FILE_UPLOAD_MAX_BYTES:
            self._send_json(
                {"error": f"That file is over the "
                          f"{_FILE_UPLOAD_MAX_BYTES}-byte upload cap."},
                403)
            return
        if not self.session.valid_token(token, self._client_ip()):
            self._send_json(
                {"error": "Not paired — enter the PIN first."}, 401)
            return
        # Basename only: no traversal, ever — a filename carrying a
        # path is reduced to its last component, then resolved under
        # the root by _resolve_file like every other file path.
        filename = Path(filename.replace("\\", "/")).name
        stem = filename.split(".", 1)[0].upper()
        if (not filename or len(filename) > 200
                or len(filename.encode("utf-8")) > 255
                or filename in (".", "..")
                or filename != filename.strip()
                or filename != filename.rstrip(". ")
                or any(ch in filename for ch in ':*?"<>|')
                or any(ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F
                       or 0xD800 <= ord(ch) <= 0xDFFF
                       or unicodedata.category(ch) == "Cf"
                       for ch in filename)
                or stem in ("CON", "PRN", "AUX", "NUL")
                or (len(stem) == 4 and stem[:3] in ("COM", "LPT")
                    and stem[3].isdigit())):
            self._send_json({"error": "That filename is not usable."},
                            400)
            return
        path, error = self._resolve_file(filename)
        if error or path is None:
            self._send_json({"error": error or "No shared folder."},
                            403)
            return
        try:
            is_dir = path.is_dir()
        except OSError:
            self._send_json({"error": "That filename is not usable."},
                            400)
            return
        if is_dir:
            self._send_json(
                {"error": "A folder with that name is already in "
                          "the shared folder - rename the file on "
                          "the phone and upload again."}, 409)
            return
        try:
            with open(path, "xb") as handle:
                handle.write(data)
        except FileExistsError:
            self._send_json(
                {"error": "A file with that name is already in "
                          "the shared folder - rename it on the "
                          "phone and upload again."}, 409)
            return
        except OSError as exc:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            self._send_json(
                {"error": "Could not save the file, and the "
                          "partial copy was removed. "
                          + plain_error_text(exc)}, 500)
            return
        if not self.session.valid_token(token, self._client_ip()):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            self._send_json(
                {"error": "Not paired — enter the PIN first. "
                          "The upload was removed."}, 401)
            return
        _audit("companion_files",
               f"uploaded {_flat_echo(filename, 120)} "
               f"({len(data)} bytes)")
        try:
            from .file_qa import set_current_files
            set_current_files([str(path)])
        except Exception:  # noqa: BLE001 — context never breaks upload
            pass
        self._send_json({"ok": True, "name": filename,
                         "path": filename, "size": len(data)})

    def _post_notify(self) -> None:
        """Phase 16 (16e) Route B, automation seam: POST
        /api/notify {text} sets the banner the phone page shows
        on its next /api/status poll. Same session-token auth as
        every other POST here; the funnel tool notify_my_phone
        is the voice path to the same banner."""
        token = self._require_session()
        if token is None:
            return
        body = self._read_json() or {}
        ok, text = self.session.notify(
            body.get("text"), token=token, ip=self._client_ip())
        if not ok:
            self._send_json({"error": text}, 400)
            return
        self._send_json({"notified": True, "text": text})

    def _post_power(self) -> None:
        if self._require_session() is None:
            return
        body = self._read_json() or {}
        raw_action = _string_field(body, "action")
        action = (raw_action or "").strip().lower()
        if action not in ("lock", "sleep", "shutdown", "restart"):
            self._send_json({"error": f"Unknown power action: {_flat_echo(action)!r}."}, 400)
            return
        if "confirm" in body and body.get("confirm") is not True:
            self._send_json(
                {"error": f"{action} was not confirmed - nothing "
                          "was done."}, 400)
            return
        if action == "lock":
            payload, status = _funnel_call("lock_screen", {})
            self._send_json(payload, status)
            return
        if action in ("shutdown", "restart") \
                and body.get("confirm") is not True:
            # Two-step by design: the phone confirms first, and the
            # request must carry confirm=true too. This tap is the
            # phone-side guard against a fat finger, not the
            # approval — the funnel's own desktop confirmation
            # still follows.
            self._send_json(
                {"error": f"{action} needs a confirmation — tap it again "
                          "on the phone to confirm."}, 400)
            return
        # Sleep, shutdown and restart all go through the funnel's
        # power_control, which the funnel gates wholesale: the
        # desktop confirmation pops and this request waits up to
        # 60 s for the owner's answer. confirm=true is the tool's
        # own flag for shutdown/restart; sleep does not take it.
        args = {"action": action}
        if action in ("shutdown", "restart"):
            args["confirm"] = True
        payload, status = _funnel_call("power_control", args)
        self._send_json(payload, status)


# ---------------------------------------------------------------------------
# Funnel tools
# ---------------------------------------------------------------------------
@_funnel_only_fn
def _tool_start_companion(port: int = 8765, files_root: str = "") -> str:
    if isinstance(port, bool) or not isinstance(port, int):
        return ("Give the port as a whole number (default 8765, "
                "or 0 to pick one).")
    if not isinstance(files_root, str):
        return "Give files_root as a folder path, or leave it empty."
    _ok, message = get_session().start(port, files_root)
    return message


@_funnel_only_fn
def _tool_stop_companion() -> str:
    _ok, message = get_session().stop()
    return message


@_funnel_only_fn
def _tool_companion_status() -> str:
    info = get_session().status()
    if not info.get("running"):
        return "The companion is not running."
    lines = [
        f"Companion running at {info['url']} "
        f"(up {info['uptime_s']} seconds, {info['paired_devices']} of "
        f"{info['max_devices']} devices paired).",
        "Screen sharing is " + (
            "ON." if info["screen_on"]
            else f"OFF ({info['screen_reason']})."),
        "Files are " + (
            f"shared from {info['files_root']}." if info["files_on"]
            else "off (no files_root)."),
    ]
    # Mac Phase 6 (Group C): the firewall fix path rides the
    # status on darwin (see status()).
    if info.get("firewall_hint"):
        lines.append(str(info["firewall_hint"]))
    return "\n".join(lines)


@_funnel_only_fn
def _tool_companion_pairing() -> str:
    ok, info = get_session().pairing_info()
    if not ok:
        return str(info)
    assert isinstance(info, dict)
    lines = [
        f"Pairing URL: {info['url']}",
    ]
    if info.get("qr_path") and not info.get("pin_shown_on_laptop"):
        lines.append(f"QR code (open to show the phone): {info['qr_path']}")
    lines.append(str(info["note"]))
    return "\n".join(lines)


@_funnel_only_fn
def _tool_notify_my_phone(text: str = "") -> str:
    """Phase 16 (16e) Route B: "Tell my phone the download
    finished." Sets the banner the phone page shows on its next
    poll — PC -> phone on the same LAN + PIN + token auth, no
    cloud push. Works only while the companion page is open on
    the phone; the banner expires after 5 minutes. Free by
    design (class "companion", like start/stop): the consent
    lives in the module (the companion only runs when the owner
    started it, and the phone only shows it when paired)."""
    ok, result = get_session().notify(text)
    if not ok:
        return result
    if not get_session().status().get("paired_devices"):
        return ("No phone is paired yet, so nothing has seen "
                "it - the banner \"%s\" will show on the "
                "companion page if a phone pairs and checks in "
                "within 5 minutes." % result)
    seen = get_session().last_seen()
    if seen is None or time.time() - seen > 30:
        return ("A phone is paired but has not checked in "
                "recently, so it may not see the banner \"%s\" "
                "before it expires in 5 minutes." % result)
    return ("Sent to your phone — it will show \"%s\" on the "
            "companion page the next time it checks in, "
            "within 5 minutes." % result)


def register_all(registry) -> None:
    """Register the four companion tools (R7-5, kovrel pattern)."""
    registry.register(
        name="start_companion",
        description="Start VYUK's phone companion: a small server on the local Wi-Fi only, so the phone browser becomes a remote for this laptop - live screen, touchpad, keyboard, media, clipboard, files and lock/sleep/shutdown. Pairing needs the 6-digit PIN shown in the pairing dialog on the laptop screen (it changes every start; the PIN never appears in this tool result, so tell the user to read it on the laptop screen). The server never starts on its own and stops with stop_companion. Use when the user asks to control the laptop from their phone.",
        parameters={
            "type": "object",
            "properties": {
                "port": {"type": "integer", "description": "Port to listen on (default 8765; 0 picks the first free port from 8765)"},
                "files_root": {"type": "string", "description": "Optional folder the phone may browse and download from (default: none — no file access until a folder is given)"},
            },
            "required": [],
        },
        handler=_tool_start_companion,
    )
    registry.register(
        name="stop_companion",
        description="Stop the phone companion server. The PIN and every pairing die with it. Use when the user asks to stop the phone remote.",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=_tool_stop_companion,
    )
    registry.register(
        name="companion_status",
        description="Say whether the phone companion is running, where it listens, whether screen sharing and files are on, and how many phones are paired. It only reports — it never starts or stops anything, and it never shows the PIN.",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=_tool_companion_status,
    )
    registry.register(
        name="companion_pairing",
        description="Show the phone-pairing details again: the URL, and the pairing dialog with the current 6-digit PIN and QR code on the laptop screen. The PIN never appears in this tool result - tell the user to read it on the laptop screen. Use when the user asks how to connect their phone.",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=_tool_companion_pairing,
    )
    registry.register(
        name="notify_my_phone",
        description="Send a short banner to the phone: 'Tell my phone the download finished.' The banner shows on the companion page on the phone the next time it checks in (it polls every couple of seconds while open). Works only while the companion is running and the phone page is open; the banner expires after 5 minutes. Use when the user asks to tell their phone something.",
        parameters={
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": (
                        "The short message to show on the phone "
                        "(280 characters max)")},
            },
            "required": ["text"],
        },
        handler=_tool_notify_my_phone,
    )
