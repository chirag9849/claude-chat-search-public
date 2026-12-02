"""Deterministic fake chat history for ONE fictional person, used to judge search quality.

The person: Lucía, a junior financial analyst at a tile maker in Valencia, Spain, who started
a part-time Master in Finance in mid 2025 and builds small apps on Windows with Claude as a
hobby. She writes in English, often mixed with Spanish. Everything here is invented: app
names, the family bakery, companies in case studies, friends (common first names only).

`build(root)` writes:
  root/home/.claude/projects/<encoded cwd>/<session>.jsonl   (Claude Code sessions)
  root/home/.claude/projects/<encoded cwd>/<session>/subagents/agent-*.jsonl
  root/home/Downloads/data-2026-12-01-09-14-22.zip            (claude.ai export)
  root/home/Downloads/Asturias photos.zip                     (an unrelated zip)

and returns {"home": Path, "ids": {chat_key: index id}, "titles": {chat_key: title},
"dates": {chat_key: iso}}. Chat keys ("C01".."C70") are stable and used by queries.py.

There are ~70 hand-written "core" chats (C01..C70) plus, by default, 250 generated
background chats (N000..) so ranking matters: a two-year history is hundreds of chats,
and with only 70 the top 5 would be 7% of everything.
"""

from __future__ import annotations

import json
import random
import uuid
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional

NS = uuid.UUID("6f1c2d4e-0000-4000-8000-0000000c0ffe")
EXPORT_NAME = "data-2026-12-01-09-14-22.zip"

U_HOME = "C:\\Users\\lucia"
PROJ = U_HOME + "\\projects"


def cid(key: str) -> str:
    return str(uuid.uuid5(NS, key))


# --------------------------------------------------------------------------- turn helpers

def U(text: str, att=None, files=None) -> dict:
    """User turn. att: [(file_name, extracted_text)] (web). files: [file_name] (web images)."""
    return {"r": "u", "text": text, "att": att or [], "files": files or []}


def A(text: str, tools=None, art=None, cf=None) -> dict:
    """Assistant turn. tools: code tool calls. art: web artifacts. cf: web create_file."""
    return {"r": "a", "text": text, "tools": tools or [], "art": art or [], "cf": cf or []}


def Q(text: str) -> dict:  # prompt typed while Claude was busy (queued_command attachment)
    return {"r": "q", "text": text}


def F(path: str) -> dict:  # @-mentioned file attachment
    return {"r": "f", "path": path}


def CMD(name: str) -> dict:  # slash command
    return {"r": "cmd", "name": name}


def W(path, content):
    return ("Write", {"file_path": path, "content": content}, "File created successfully at: " + path)


def E(path, old, new):
    return ("Edit", {"file_path": path, "old_string": old, "new_string": new},
            "The file " + path + " has been updated.")


def R(path, result):
    return ("Read", {"file_path": path}, result)


def B(cmd, out):
    return ("Bash", {"command": cmd, "description": "Run command"}, out)


def G(pattern, out):
    return ("Grep", {"pattern": pattern}, out)



# --------------------------------------------------------------------------- long-chat expanders

def _feeder_motion_loop(rng: random.Random, cwd: str) -> List[dict]:
    scen = ["the wind moved the lemon tree branches", "the neighbour's cat walked along the railing",
            "a cloud shadow passed over the terrace", "the sprinkler came on", "a plastic bag blew across",
            "the laundry on the line moved", "a pigeon landed on the roof edge", "the sun hit the glass at 6pm",
            "rain drops were on the lens", "the awning flapped", "a moth flew at the lens at night",
            "the street light flickered"]
    fixes = [
        ("require 3 consecutive frames with a bird box before saving a clip", "if conf > CONF:", "if conf > CONF and self._streak(conf) >= 3:"),
        ("mask the tree branches out with a motion zone polygon", "boxes = model(frame)", "if not zone.has_motion(frame):\n        continue\n    boxes = model(frame)"),
        ("add a 20 second cooldown after every saved clip", "self.last_clip = 0", "self.last_clip = 0\n        self.cooldown = 20"),
        ("run MOG2 background subtraction before the detector sees the frame", "frame = cam.read()", "frame = cam.read()\n    moving = bg.apply(frame)"),
        ("raise the confidence threshold for the 'bird' class a little", "CONF = 0.25", "CONF = 0.42"),
        ("log every detection above 0.3 to logs/detections.csv so we can see the distribution", "def on_box(self, conf):", "def on_box(self, conf):\n        if conf > 0.3:\n            self.csv.writerow([time.time(), conf])"),
    ]
    misses = ["it missed a hoopoe sitting right on the feeder", "it missed 4 sparrows out of 10 this morning",
              "it ignores the small birds when they land fast", "it doesn't record anything when it's cloudy",
              "it misses the first visit every morning"]
    out = []
    for i in range(50):
        if rng.random() < 0.7:
            s = rng.uniform(0.5, 0.8)
            out.append(U(f"false trigger again when {rng.choice(scen)}. confidence was {s:.2f}"))
        else:
            out.append(U(f"now {rng.choice(misses)}"))
        desc, old, new = rng.choice(fixes)
        tools = [E(cwd + "\\comedero\\detect.py", old, new)]
        if rng.random() < 0.5:
            tools.append(B("python -m pytest tests/test_detect.py -q",
                           f"{rng.randint(6, 14)} passed in {rng.uniform(1, 4):.2f}s"))
        out.append(A(f"Let's {desc}. That should cut the empty clips without missing too many real visits.", tools))
    return out


def _recetario_access_loop(rng: random.Random, cwd: str) -> List[dict]:
    asks = [
        "Tía Carmen says the login link opens a blank page on her iPad Safari",
        "the link expires before abuela even opens the mail, make it 72 hours",
        "can the same link be used on two tablets? it shouldn't",
        "someone could guess a short token, make it longer and add rate limiting",
        "show each cousin how many recipes they added this month",
        "I want to remove Javi's access, he forwarded the link to his whole football team",
        "hash the tokens, don't store them plain",
        "the welcome screen should say who added them",
        "add an admin page listing all family members and their status",
        "Marta pasted the link with a space at the end and it failed",
        "if I turn on read-only mode the app should show a polite message",
        "the login email lands in spam for hotmail",
    ]
    files = ["server\\access.py", "server\\sessions.py", "web\\login.html", "server\\ratelimit.py", "server\\admin.py"]
    out = []
    for i in range(50):
        ask = rng.choice(asks)
        out.append(U(ask))
        f = rng.choice(files)
        tools = [E(cwd + "\\" + f, "# TODO", "# handled: " + ask[:40])]
        if rng.random() < 0.4:
            tools.append(B("pytest tests/test_access.py -q", f"{rng.randint(10, 25)} passed"))
        out.append(A("Done. I updated " + f.replace("\\", "/") + " so the login link flow handles this; "
                     "each link still opens exactly one session.", tools))
    return out


def _horno_loop(rng: random.Random, cwd: str) -> List[dict]:
    customers = ["Bar Paco", "Cafetería Sol", "Colegio San José", "Hotel Marina",
                 "Restaurante Lola", "Frutería Ana", "Residencia Los Pinos", "Bar El Puerto"]
    complaints = [
        "todavía sale que quedan {x} kg de harina, deberían ser {y}",
        "los pedidos de {p} no salen ordenados por fecha",
        "the opening stock is added twice after the {p} order",
        "las devoluciones de {p} salen con el signo al revés",
        "papá dice que el inventario no cuadra con el del molino, hay {d} kg de diferencia",
        "after I enter the delivery for {p} it disappears when I refresh the page",
        "cuando {p} tiene dos pedidos el mismo día el total de masa sale mal",
    ]
    fixes = ["sort by (date, id) before computing the running stock",
             "add the opening stock once, outside the loop",
             "store returns as negative quantities and stop flipping them in the template",
             "commit the session after inserting the delivery",
             "round to 2 decimals with Decimal instead of float",
             "compute the stock in SQL with a window function SUM() OVER (ORDER BY date, id)"]
    out = []
    for i in range(50):
        p = rng.choice(customers)
        x = rng.randint(200, 4800)
        out.append(U(rng.choice(complaints).format(p=p, x=x, y=x - rng.randint(5, 300), d=rng.randint(2, 90))))
        fx = rng.choice(fixes)
        tools = [E(cwd + "\\horno\\stock.py", "stock = ", "stock = 0  # " + fx[:30])]
        if rng.random() < 0.5:
            tools.append(B("python -m pytest tests -q", f"{rng.randint(8, 20)} passed"))
        out.append(A(f"Entendido. The fix is to {fx}. I changed horno/stock.py; reload the {p} orders and check.", tools))
    return out


def _casecomp_loop(rng: random.Random) -> List[dict]:
    asks = ["make slide {n} crisper, it's too texty", "the judges will ask about cost per delivery, add a line on slide {n}",
            "can you redo the TAM SAM SOM on slide {n} with pharmacy counts", "slide {n} needs one big number",
            "Irene thinks slide {n} contradicts the financials slide", "cut slide {n} to 3 bullets",
            "add a risk and mitigation table on slide {n}", "the pilot plan on slide {n} sounds vague"]
    out = []
    for i in range(50):
        n = rng.randint(2, 12)
        out.append(U(rng.choice(asks).format(n=n)))
        out.append(A(f"Here is a tighter version of slide {n}: one headline, three supporting points, "
                     f"and the number of rural pharmacies we can serve in year one ({rng.randint(4, 30)}00)."))
    return out


# --------------------------------------------------------------------------- the chats

CHATS: List[dict] = []


def chat(**kw):
    CHATS.append(kw)


COM = PROJ + "\\comedero"
REC = PROJ + "\\recetario"
HORNO = U_HOME + "\\OneDrive\\Desktop\\horno app"

# ---- Bird feeder camera "Comedero" ---------------------------------------------------------
chat(key="C01", src="code", when="2026-03-14 18:20", cwd=COM, branch="main",
     summary="Comedero empty clips from motion", long=lambda r: _feeder_motion_loop(r, COM),
     turns=[
         U("my bird feeder camera keeps saving clips with no bird in them. I'm using the stock YOLOv8n 'bird' class "
           "for now until I train my own model on empty feeder frames. It records like 20 clips an hour when "
           "nothing is there"),
         A("Let me look at the detection loop first.", [R(COM + "\\comedero\\detect.py",
           "from ultralytics import YOLO\nCONF = 0.25\nmodel = YOLO('yolov8n.pt')\n...")]),
         A("A confidence of 0.25 is the default and quite permissive for a garden with moving leaves. There is also no "
           "debounce, so one swaying branch can save several clips. I'll add a detection log first so we tune with data.",
           [W(COM + "\\tests\\test_detect.py", "def test_debounce():\n    ...")]),
         Q("also log the confidence to a csv"),
         F(COM + "\\logs\\detections.csv"),
     ],
     tail=[U("ok it's much better now, maybe 1 empty clip per afternoon. commit this"),
           A("Committed as 'detect: motion gate, debounce, cooldown'.", [B('git commit -am "detect: motion gate, debounce, cooldown"', "[main 4c1a9e2] detect: motion gate, debounce, cooldown")])],
     sub=["Researched training a custom detector: collect ~2000 frames from the feeder, label them in Label Studio, "
          "add negatives of the empty feeder at every time of day, and fine-tune YOLOv8n for 50 epochs."])

chat(key="C02", src="code", when="2026-03-29 22:05", cwd=COM, branch="timelapse",
     turns=[
         U("the daily timelapse stutters, and the overlay with the bird names in spanish shows 'Ã±' instead of ñ in "
           "'Pájaro carpintero' and 'Petirrojo'. english names are fine. using ffmpeg drawtext"),
         A("Stutter usually means frames are written at an uneven rate while ffmpeg assumes a fixed one.",
           [R(COM + "\\comedero\\timelapse.py", "def render(day):\n    run(['ffmpeg', '-r', '25', '-i', pattern, ...])")]),
         A("I'll pass -framerate from the capture config instead of hard coding 25, and write the label to a UTF-8 "
           "text file used with drawtext's textfile= option. Passing it on the Windows command line went through "
           "cp1252, which explains the broken letters.",
           [E(COM + "\\comedero\\timelapse.py", "'-r', '25'", "'-framerate', str(cfg.capture_fps)")]),
         U("vale, ya va bien. also the visit counter shows 1,500 but in Spain we write 1.500"),
         A("I added a small formatter that uses Spanish number grouping for the overlay (1500 -> '1.500').",
           [W(COM + "\\comedero\\numbers_es.py", "def group(n): ...")]),
     ])

chat(key="C03", src="web", when="2026-02-20 11:40", name="Building an offline bird feeder camera",
     turns=[
         U("I want to build a camera for the bird feeder on my terrace that runs fully offline on a Raspberry Pi 5. "
           "It should spot birds, name the species and make a daily timelapse. What stack?"),
         A("A solid offline stack: detection with YOLOv8n through ultralytics (or MobileNet SSD on a Coral USB "
           "accelerator if you want more frames per second); species with a small classifier fine-tuned on garden "
           "birds, or BirdNET on a cheap USB microphone, since calls are often easier than pictures; storage as short "
           "clips plus a CSV of detections; and the timelapse with ffmpeg once a day. On a Pi 5, YOLOv8n at 320 px runs "
           "at roughly 8-10 frames per second."),
         U("birdnet vs a vision model for spanish garden birds?"),
         A("BirdNET is very good for sparrows, great tits, blackbirds and robins because they call a lot. A vision "
           "model is better at the feeder itself, where birds eat quietly. Many people combine both, and also keep an "
           "'empty feeder' class so the detector learns what nothing looks like."),
         U("what should I name it"),
         A("Some ideas: Comedero, Pajarera, Alpiste, Vecino. 'Comedero' is simply the Spanish word for feeder, short "
           "and easy to say."),
     ])

chat(key="C04", src="code", when="2026-05-02 20:10", cwd=COM, branch="main", custom_title="comedero pi deploy",
     turns=[
         U("deploying comedero on the raspberry pi. after reboot the usb camera is not found and the service crashes"),
         A("The service starts before the USB video device is ready. Let me check the unit file.",
           [R(COM + "\\deploy\\comedero.service", "[Unit]\nDescription=Comedero camera\n[Service]\nExecStart=/home/pi/comedero/.venv/bin/python -m comedero")]),
         A("I'll add a dependency on the device, a restart policy, and open the camera by name instead of index 0.",
           [E(COM + "\\deploy\\comedero.service", "[Service]", "[Unit]\nAfter=dev-video0.device\n[Service]\nRestart=on-failure\nRestartSec=5"),
            E(COM + "\\comedero\\camera.py", "cv2.VideoCapture(0)", "open_camera('USB 2.0 Camera')")]),
         U("also after around 2 hours the motion detection just stops, no error"),
         A("Memory grows steadily: the frame buffer in camera.py is appended to and never trimmed. I capped it at 10 "
           "seconds and added a watchdog that restarts the reader if no frames arrive for 30 seconds.",
           [E(COM + "\\comedero\\camera.py", "self.buf.append(frame)", "self.buf.append(frame)\n        del self.buf[:-300]"),
            B("journalctl -u comedero -n 20", "May 02 22:41 raspberrypi python[812]: reader alive, rss=212MB")]),
     ])

# ---- Family recipe book "Recetario" --------------------------------------------------------
chat(key="C05", src="code", when="2026-07-10 23:30", cwd=REC, branch="family-access", custom_title="login links for the family",
     long=lambda r: _recetario_access_loop(r, REC),
     turns=[
         U("I want to share recetario with the family without making it public. idea: I send each person a one-time "
           "login link by email, they open it, and their tablet stays signed in. I can remove someone if needed"),
         A("That works. Plan: a members table (token_hash, name, created_at, expires_at, revoked), a /login endpoint "
           "that checks the token once and sets a long-lived session cookie, and a check of the session on every "
           "request so you can remove people.",
           [W(REC + "\\server\\access.py", "def create_link(name, days=3):\n    token = secrets.token_urlsafe(32)\n    ..."),
            W(REC + "\\server\\sessions.py", "def start_session(token, device):\n    ...")]),
         Q("use argon2 for the token hash"),
     ],
     tail=[U("perfect, all 9 family members are in. abuela already added 40 recipes lol"),
           A("Ha. The admin page shows recipes per person, so you can see who is most active.")],
     sub=["Reviewed access.py for timing attacks: compare hashes with hmac.compare_digest; rate limit /login to 5 tries per IP per 15 min."])

chat(key="C06", src="code", when="2026-06-18 21:00", cwd=REC, branch="main", summary="Nutrition lookup with fallback and cost caps",
     turns=[
         U("recetario should get nutrition facts for each ingredient from the free food database first and only use "
           "the paid one when the free one doesn't know it. and if a provider returns 429, fall back to the next one "
           "automatically"),
         A("I'll add a lookup chain with an ordered provider list, a local cache, and retry on 429 and 5xx.",
           [W(REC + "\\recetario\\nutrition.py", "PROVIDERS = ['openfoodfacts', 'edamam']\ndef lookup(ingredient): ..."),
            W(REC + "\\recetario\\providers.py", "class Provider: ...")]),
         U("also track what the paid one costs per month and stop at a cap in euros"),
         A("Added a usage ledger: calls times the per-call price, in EUR, from config.toml. Lookups past the cap use "
           "the cache only and the recipe shows 'nutrition pending'.",
           [W(REC + "\\recetario\\usage.py", "def charge(provider, calls): ..."),
            E(REC + "\\config.toml", "[limits]", "[limits]\nmonthly_cap_eur = 5\nprice_per_call_eur = 0.002")]),
         CMD("/compact"),
         U("the import breaks when it falls back in the middle of a batch"),
         A("Fallback is only safe before the first row of a batch is written. I now collect the whole batch first and "
           "only retry if nothing has been saved yet.", [E(REC + "\\recetario\\nutrition.py", "for row in rows:", "rows = list(rows)\n    for row in rows:")]),
     ])

chat(key="C07", src="web", when="2026-08-03 16:15", name="Shipping desktop app to family (Win + Mac)",
     turns=[
         U("my python desktop app (pywebview + fastapi) that scans old recipe cards works on my windows laptop. my "
           "parents have macbooks. how do I package it for both and push updates without them reinstalling every time"),
         A("Use PyInstaller on each platform (you need a Mac, or a GitHub Actions macos runner, for the Mac build). For "
           "updates, have the app check a small JSON manifest on start (latest version, download URLs, sha256) and "
           "download the new build. Unsigned Mac apps hit Gatekeeper, so either sign and notarize ($99/year) or tell "
           "your parents to right-click > Open the first time.",
           cf=[("/mnt/user-data/outputs/build_mac.sh", "pyinstaller --windowed --name Recetario app.py"),
               ("/mnt/user-data/outputs/update_manifest.json", '{"version": "1.4.0"}')]),
         U("and a way to remove access? if someone loses their laptop"),
         A("Same manifest: add a 'revoked_devices' list or a per-device check endpoint. The app checks at launch and "
           "every few hours; if a device is revoked, it signs out and asks for a new login link. Keep it fail-open for "
           "network errors so a flaky connection doesn't lock out your family."),
         U("github actions yaml for both please"),
         A("Here is a workflow with a matrix over windows-latest and macos-14 that uploads both builds to a release.",
           art=[("release-yml", "release.yml", "application/vnd.ant.code", "jobs:\n  build:\n    strategy:\n      matrix:\n        os: [windows-latest, macos-14]")]),
     ])

# ---- Browser extensions ------------------------------------------------------------------
SL = PROJ + "\\sublingo"
chat(key="C08", src="code", when="2025-11-08 01:10", cwd=SL, branch="master",
     turns=[
         U("make a chrome extension that shows two subtitle lines at once, spanish and english, when I watch youtube "
           "and netflix. I want to pick up english vocabulary from series"),
         A("I'll build it with Manifest V3: a content script finds the playing <video>, reads its text tracks, and "
           "draws a second caption line under the first in the language you choose in the popup.",
           [W(SL + "\\manifest.json", '{"manifest_version": 3, "name": "SubLingo", "content_scripts": [...]}'),
            W(SL + "\\content.js", "function secondLine(video) {\n  const tracks = video.textTracks;\n  ...\n}"),
            W(SL + "\\popup.html", "<label>Second language <select id=lang>...")]),
         U("netflix shows nothing in textTracks"),
         A("Netflix draws captions as DOM nodes inside .player-timedtext instead of exposing text tracks. Fallback: "
           "watch that container with a MutationObserver and fetch the second language from the subtitle list the "
           "player already downloaded.",
           [E(SL + "\\content.js", "const cues = readTracks(video);", "const cues = isNetflix() ? watchTimedText() : readTracks(video);")]),
         U("works!! the second line covers the progress bar now though"),
         A("The second line sits at the bottom of the player and overlaps the controls. I move it up by the height "
           "of the control bar while the controls are visible.", [E(SL + "\\content.js", "line.style.bottom", "line.style.bottom = controlsHeight() + 'px';\n  line.style.bottom")]),
     ])

chat(key="C09", src="web", when="2025-10-12 19:45", name="Tab suspender extension",
     turns=[
         U("chrome eats 6gb ram with my 40 tabs. can you write a small extension that puts tabs to sleep after 20 min of not using them"),
         A("Here is TabNap, a Manifest V3 extension. It uses chrome.alarms to check every minute and "
           "chrome.tabs.discard() on tabs idle longer than your limit, skipping pinned tabs and tabs playing audio.",
           art=[("tabnap", "TabNap background.js", "application/vnd.ant.code", "chrome.alarms.create('check', {periodInMinutes: 1});\nchrome.tabs.discard(tab.id)")]),
         U("can it skip google docs too"),
         A("Added a whitelist in options with docs.google.com prefilled."),
     ])

JJ = PROJ + "\\jobjot"
chat(key="C10", src="code", when="2026-01-22 14:30", cwd=JJ, branch="main", summary="LinkedIn job saver extension",
     turns=[
         U("i'm applying to like 50 graduate analyst roles. make me a browser extension with a button on linkedin job "
           "pages that saves company, role, location and link into my google sheet"),
         A("I'll make JobJot: a content script that reads the job card, and a background worker that appends a row "
           "through a Google Apps Script web app (simpler than OAuth for a personal sheet).",
           [W(JJ + "\\manifest.json", '{"manifest_version": 3, "name": "JobJot"}'),
            W(JJ + "\\content.js", "const title = document.querySelector('.job-details-jobs-unified-top-card__job-title')"),
            W(JJ + "\\apps_script.gs", "function doPost(e) { SpreadsheetApp.getActive().appendRow(...) }")]),
         U("the button disappears when I click another job in the list"),
         A("LinkedIn is a single page app, so I watch URL changes with a MutationObserver and re-inject the button.",
           [E(JJ + "\\content.js", "inject();", "new MutationObserver(inject).observe(document.body, {childList: true, subtree: true});")]),
     ])

chat(key="C11", src="web", when="2025-12-01 10:05", name="Chrome Web Store rejection",
     turns=[
         U("my extension got rejected from the chrome web store. 'Violation: Use of Permissions. Requesting but not "
           "using the following permission(s): tabs. Also <all_urls> host permission needs justification'. "
           "what do I write", att=[("Rejection email.txt", "Item: SubLingo. Violation reference: Purple Potassium. Requesting but not using the following permission(s): tabs")]),
         A("Remove the unused 'tabs' permission from manifest.json. For host permissions, narrow <all_urls> to the "
           "video sites you support (youtube.com, netflix.com, primevideo.com, disneyplus.com), or keep it and justify: "
           "'The content script must run on pages with an HTML5 video to read its subtitle tracks; no page data is "
           "stored or transmitted.' You also need a privacy policy URL even if you collect nothing."),
         U("write the privacy policy, short"),
         A("Here is a one-paragraph privacy policy you can host on GitHub Pages.",
           art=[("pp", "SubLingo privacy policy", "text/markdown", "SubLingo does not collect, store or transmit any personal data...")]),
     ])

chat(key="C61", src="code", when="2026-11-26 21:40", cwd=SL, branch="v2",
     summary="SubLingo v2: per-site languages and Firefox port",
     turns=[
         U("sublingo v2: remember the language pair per website, and port it to firefox"),
         A("Per-site settings go into chrome.storage.sync keyed by hostname, so netflix.com and youtube.com can use "
           "different pairs. Firefox supports MV3 but needs a browser_specific_settings.gecko.id and uses background "
           "scripts instead of a service worker.",
           [R(SL + "\\manifest.json", '{"manifest_version": 3, "name": "SubLingo", "version": "1.2.0"}'),
            W(SL + "\\manifest.firefox.json", '{"browser_specific_settings": {"gecko": {"id": "sublingo@lucia.example"}}}'),
            E(SL + "\\content.js", "let pair = DEFAULT;", "let pair = (await chrome.storage.sync.get(location.host))[location.host] ?? DEFAULT;")]),
         U("web-ext lint says something about innerHTML"),
         A("Replaced innerHTML in popup.js with textContent and createElement.",
           [B("npx web-ext lint", "0 errors, 0 warnings")]),
     ])

# ---- Android medicine reminder "PillPal" ----------------------------------------------------
PP = U_HOME + "\\AndroidStudioProjects\\PillPal"
chat(key="C12", src="code", when="2025-09-15 00:40", cwd=PP, branch="main", summary="Medicine reminders stop firing",
     turns=[
         U("the reminders stop firing after a few hours on my grandmother's redmi phone (android 14). works fine on "
           "the emulator"),
         A("MIUI/HyperOS aggressively kills background work and delays inexact alarms. Let me look at the receiver.",
           [R(PP + "\\app\\src\\main\\java\\com\\example\\pillpal\\ReminderReceiver.kt", "class ReminderReceiver : BroadcastReceiver() {\n  override fun onReceive(context: Context, intent: Intent) {...}")]),
         A("Three fixes: schedule with setExactAndAllowWhileIdle and the SCHEDULE_EXACT_ALARM permission, schedule "
           "everything again after BOOT_COMPLETED, and ask to disable battery optimisation and enable Autostart (deep "
           "link to the MIUI security app).",
           [E(PP + "\\app\\src\\main\\java\\com\\example\\pillpal\\ReminderReceiver.kt", "override fun onReceive(",
              "private fun reschedule(context: Context) { Alarms.scheduleAll(context) }\n  override fun onReceive("),
            W(PP + "\\app\\src\\main\\java\\com\\example\\pillpal\\RescheduleWorker.kt", "class RescheduleWorker(...) : CoroutineWorker(...)")]),
         U("gradle sync fails now: Could not find androidx.work:work-runtime-ktx:2.9.1"),
         A("Missing google() in settings.gradle.kts repositories.", [E(PP + "\\settings.gradle.kts", "mavenCentral()", "google()\n        mavenCentral()")]),
     ])

chat(key="C13", src="web", when="2025-09-02 22:30", name="",
     turns=[
         U("my grandmother keeps forgetting her blood pressure tablets. I want an app that rings at fixed times with a "
           "big 'Taken' button, and messages me if she doesn't tap it within 30 minutes. how would I build that"),
         A("Use AlarmManager exact alarms to fire at each dose time, show a full-screen notification with large "
           "buttons, and store every dose in a Room database. If nothing is tapped after 30 minutes, a second alarm "
           "sends you a message through a small server or a Telegram bot. Keep the text huge and the colours high "
           "contrast."),
         U("room schema?"),
         A("Entity DoseEntry(id, medicine, scheduledAt, takenAt, missed, notifiedFamily) with an index on "
           "(medicine, scheduledAt), plus a Medicine table with name, dose and times.",
           art=[("schema", "DoseEntry.kt", "application/vnd.ant.code", "@Entity(tableName = \"doses\")\ndata class DoseEntry(...)")]),
         U("name ideas"),
         A("PillPal, DoseBuddy, Recuerda, TomaYa."),
     ])

# ---- Bluetooth humidity logger -------------------------------------------------------------
HL = U_HOME + "\\AndroidStudioProjects\\HumiLog"
chat(key="C14", src="code", when="2025-06-21 15:20", cwd=HL, branch="main", summary="BLE humidity sensor logger app",
     turns=[
         U("el baño tiene moho. our bathroom has mould and I bought a cheap xiaomi LYWSD03MMC thermometer. make an "
           "android app that reads temperature and humidity from it over bluetooth and logs them"),
         A("The stock firmware encrypts its readings. The easy way is the pvvx custom firmware, flashed from a web "
           "page, which puts temperature and humidity in the BLE advertisement as service data under UUID 0x181A. "
           "Then the app only has to scan, no pairing.",
           [W(HL + "\\app\\src\\main\\java\\com\\example\\humilog\\Advert.kt", "fun parsePvvx(data: ByteArray): Reading {...}"),
            W(HL + "\\app\\src\\main\\res\\raw\\sensors.json", '{"bathroom": "A4:C1:38:00:00:00"}')]),
         U("the scan runs but no readings show up"),
         A("On Android 12 and later you need the BLUETOOTH_SCAN permission, and the scan filter must match the service "
           "data UUID, not a device name. I fixed both.", [E(HL + "\\app\\src\\main\\java\\com\\example\\humilog\\Scanner.kt", "ScanFilter.Builder().setDeviceName(name)", "ScanFilter.Builder().setServiceData(ESS_UUID, null)")]),
         U("it shows 68%!! add a chart and an alert above 70%"),
         A("Added a 24 hour chart and a notification when humidity stays above 70% for 15 minutes.",
           [E(HL + "\\app\\src\\main\\java\\com\\example\\humilog\\Alerts.kt", "val limit: Int", "val limit: Int = 70, val minutes: Int = 15")]),
     ])

chat(key="C15", src="web", when="2025-06-15 09:10", name="Bluetooth thermometers without a hub",
     turns=[
         U("which cheap temperature and humidity sensors can I read from my phone without buying a hub"),
         A("The Xiaomi LYWSD03MMC (about 5 euros) works once you flash the free pvvx firmware. Govee H5075 and "
           "ThermoPro TP357 send their readings in Bluetooth adverts out of the box. SwitchBot Meter works with its "
           "own app, or over BLE without the hub. Check that the model 'advertises' its readings."),
     ])

# ---- Family bakery app "Horno" -------------------------------------------------------------
chat(key="C16", src="code", when="2026-09-05 13:00", cwd=HORNO, branch="main", summary="Fix running flour stock in daily orders",
     long=lambda r: _horno_loop(r, HORNO),
     turns=[
         U("oye, el stock de harina sale mal. open the Bar Paco orders, after the last 3 orders the flour stock went "
           "negative. papá stopped using the app at the bakery 2 days ago"),
         A("Voy a mirarlo. Let me read the stock code.",
           [R(HORNO + "\\horno\\stock.py", "def flour_stock(day):\n    rows = Movement.query.filter_by(item='harina').all()\n    stock = 0\n    for r in rows:\n        stock += r.qty_in - r.qty_out"),
            R(HORNO + "\\data\\horno.db", "(binary sqlite file)")]),
         A("Found it: rows are not ordered, so the running stock depends on insert order, and deliveries entered later "
           "for an older date shift everything. Also the opening stock from the items table is never added.",
           [E(HORNO + "\\horno\\stock.py", ".all()", ".order_by(Movement.date, Movement.id).all()")]),
         Q("also the template should show kg/ud next to each quantity like papá's old notebook"),
     ],
     tail=[U("ahora sale todo bien. papá contento. gracias!"),
           A("¡Genial! I also added a test with the Bar Paco orders so this doesn't come back.",
             [W(HORNO + "\\tests\\test_stock.py", "def test_bar_paco_stock(): ...")])])

chat(key="C17", src="code", when="2026-10-02 19:30", cwd=HORNO, branch="whatsapp", summary="WhatsApp bot for the bakery",
     turns=[
         U("papá quiere cada tarde un resumen por WhatsApp: what we sold today, what was paid, and which orders are "
           "still to deliver. and if he types 'falta Paco' it should reply with that customer's pending orders. "
           "it's for the panadería, he won't open the app"),
         A("We can do this with the WhatsApp Cloud API: a webhook endpoint in Flask receives messages, parses commands "
           "like 'falta <customer>', and replies. A daily scheduled job sends the summary as an approved template "
           "message (free-form messages are only allowed within 24 hours of the user's last message).",
           [W(HORNO + "\\horno\\whatsapp.py", "@bp.post('/webhook')\ndef incoming():\n    ...\n    if text.lower().startswith('falta'):"),
            W(HORNO + "\\horno\\daily_summary.py", "def send_daily_summary(): ...")]),
         U("and if he types the name wrong? papá will write 'paco bar' for sure"),
         A("Fuzzy match with rapidfuzz against customer names, and if two are close, reply with options 1/2/3.",
           [E(HORNO + "\\horno\\whatsapp.py", "customer = Customer.query.filter_by(name=name).first()", "customer = best_match(name)")]),
         U("la verificación de meta falla en el webhook"),
         A("Meta first sends a GET with hub.challenge; you must echo it back as plain text when hub.verify_token "
           "matches. Added that route.", [E(HORNO + "\\horno\\whatsapp.py", "@bp.post('/webhook')", "@bp.get('/webhook')\ndef verify(): ...\n\n@bp.post('/webhook')")]),
     ])

chat(key="C18", src="web", when="2026-08-20 12:00", name="Invoice rules for a bakery in Spain",
     turns=[
         U("our family bakery sells bread and cakes to bars and hotels. what should a proper factura have, and which "
           "IVA rates", att=[("Factura antigua.jpg", "")]),
         A("A full invoice (factura completa) needs: number and series, unique and in order; date of issue; the "
           "issuer's name, address and NIF; the customer's name, address and NIF; a description of each item, "
           "quantity, unit price and tax base; the IVA rate and amount for each rate; and the total. Common bread "
           "(pan común) is at the super-reduced 4% rate, while pastries and cakes are at 10%. Check whether your "
           "invoicing software must follow the new Verifactu rules."),
         U("can my orders app print this"),
         A("Yes. Here is an HTML invoice template with the fields above, printable to A4.",
           art=[("invoice", "Factura template", "text/html", "<table class=invoice>...NIF...base imponible...IVA 4%...IVA 10%</table>")]),
     ])

chat(key="C19", src="web", when="2026-10-15 18:20", name="Payment reminder message",
     turns=[
         U("algunos bares nos deben pedidos de hace 3-4 meses. write me a polite reminder in spanish I can send on "
           "whatsapp, it shouldn't sound rude, they are old customers"),
         A("Hola {nombre}, esperamos que todo vaya bien. Os escribimos porque en vuestra cuenta quedan pendientes "
           "{importe} euros de pedidos hasta el {fecha}. Cuando os vaya bien, podéis pagarlo por Bizum al {bizum}. "
           "Muchas gracias, Horno Moreno."),
         U("un poco más suave, and an english version too"),
         A("Softer Spanish version and an English one: 'Dear {name}, hope all is well. Just a gentle reminder that "
           "{amount} euros is pending on your account as of {date}...'"),
     ])

# ---- Interviews / case competitions -------------------------------------------------------
chat(key="C20", src="web", when="2025-08-11 21:15", name="Digital Product Passport - interview prep",
     turns=[
         U("I have an interview at a sustainability consultancy on friday. explain the EU digital product passport "
           "like I'm going to be grilled on it"),
         A("The Digital Product Passport (DPP) comes from the Ecodesign for Sustainable Products Regulation (ESPR), "
           "in force since 2024. Each product, batch or model gets a unique identifier and a data carrier, usually a "
           "QR code, that links to information about it. Batteries come first under the Battery Regulation, then "
           "textiles, steel and electronics through delegated acts. Access is by role: consumers, repairers, "
           "recyclers and authorities see different parts. CIRPASS is the EU project that prepared the standards."),
         U("what's on the data carrier"),
         A("Only the unique product identifier and a link. The passport behind it holds material composition, "
           "recycled content, carbon footprint, repairability and spare parts, substances of concern, compliance "
           "documents and end-of-life instructions. Data stays with the company, in a decentralised way."),
         U("likely interview questions?"),
         A("1) How does a DPP differ from a normal product label? 2) Who pays for the data collection? 3) Why would a "
           "brand share supplier data? 4) Uses beyond compliance: resale, repair, take-back. 5) What slows adoption: "
           "missing supplier data and too many standards."),
     ])

chat(key="C21", src="web", when="2025-09-27 10:00", name="Northwind case challenge - rural pharmacies",
     long=lambda r: _casecomp_loop(r),
     turns=[
         U("our team got through round 1 of the Northwind logistics case challenge. problem: design a delivery "
           "service that gets medicines to pharmacies in small villages every day. 12 slides max. here's the brief",
           att=[("Case Brief - Round 1.pdf", "Northwind Logistics Case Challenge 2025. Design a last-mile service for "
                 "rural pharmacies in low-density regions. Evaluation: problem insight, operations, go-to-market, "
                 "unit economics.")]),
         A("Proposed storyline: 1) 4,000 pharmacies in towns under 1,000 people 2) why wholesalers serve them late "
           "3) our service: shared routes with the daily bread and mail vans 4) cold chain for insulin and vaccines "
           "5) go-to-market via the regional pharmacy associations 6) unit economics 7) risks 8) pilot plan.",
           art=[("outline", "Rural pharmacy deck outline", "text/markdown", "# Slide 1: 4,000 rural pharmacies, a delivery gap")]),
     ],
     tail=[U("final deck please, export as pptx"),
           A("Here is the final 12-slide deck.", cf=[("/mnt/user-data/outputs/Northwind_Rural_Pharmacy_Final.pptx", "pptx")]),
           U("WE WON 2nd place!!"),
           A("Congratulations to you and the team!")])

chat(key="C22", src="web", when="2025-10-20 23:50", name="DCF valuation - Inditex",
     project="Master Term 2",
     turns=[
         U("corporate finance assignment: value inditex with a DCF. I have the last 5 years financials in excel. "
           "due tomorrow 9am pls help",
           att=[("Inditex_FY24_financials (1).xlsx", "Revenue FY20 20,402 FY21 27,716 FY22 32,569 FY23 35,947 FY24 38,632 (EUR m); EBITDA margin 26-28%")]),
         A("Steps: 1) Project revenue 5 years (use 5-7% growth given the slower FY24 and the competition from online "
           "players), 2) EBITDA margin ~27%, 3) FCFF = EBIT(1-t) + D&A - capex - change in working capital, 4) WACC: "
           "net cash, so WACC ~ cost of equity = 3% + 0.9 x 6% = 8.4%, 5) terminal value with Gordon growth at 2.5%, "
           "6) discount and divide by shares."),
         U("my value per share comes way below market price, like 33 vs 50"),
         A("That's common for strong retail brands: the market prices in a long period of high returns on capital. "
           "Mention it in your write-up and show a sensitivity table of WACC (7.5-9.5%) vs terminal growth (1.5-3.5%)."),
     ])

DCF = PROJ + "\\dcf-tool"
chat(key="C23", src="code", when="2026-02-08 17:00", cwd=DCF, branch="main", summary="Python DCF model with sensitivity table",
     turns=[
         U("build me a reusable python DCF model. input: a yaml with projections, output: per share value and a WACC vs "
           "terminal growth sensitivity table. test it on Iberdrola"),
         A("I'll create dcf.py with FCFF projection, WACC from CAPM, Gordon terminal value, and a sensitivity grid.",
           [W(DCF + "\\dcf.py", "def wacc(rf, beta, erp, kd, tax, d_to_v): ...\ndef dcf(cfg): ..."),
            W(DCF + "\\companies\\iberdrola.yaml", "name: Iberdrola\nrevenue: 44741\ngrowth: [0.04, 0.04, 0.035, 0.03, 0.03]\nbeta: 0.6"),
            B("python dcf.py companies/iberdrola.yaml", "Value per share: 14.20\nSensitivity written to out/iberdrola_sensitivity.csv")]),
         F(DCF + "\\Iberdrola Annual Report 2024.pdf"),
         U("export the sensitivity table to excel with conditional formatting"),
         A("Added openpyxl export with a green-red colour scale.", [E(DCF + "\\dcf.py", "df.to_csv(out)", "export_xlsx(df, out.with_suffix('.xlsx'))")]),
     ],
     sub=["Looked up Iberdrola's 2-year weekly beta vs the IBEX 35: around 0.6; European ERP estimates range 5-6%."])

chat(key="C24", src="web", when="2025-11-25 08:30", name="Guesstimate practice",
     turns=[
         U("guesstimate: how many EV charging points does Zaragoza need by 2030. walk me through like a consulting interview"),
         A("Clarify scope (public chargers, all vehicle types?). Then: Zaragoza ~690,000 people, ~450,000 registered "
           "vehicles; EV share of the fleet by 2030 maybe 10% of cars and more for taxis and vans... Many flats have "
           "no garage, so street charging matters more than in suburbs. Assume 1 public charger per 8 EV cars -> "
           "~5,500 chargers."),
         U("what would the interviewer push back on"),
         A("The share of flats with a private garage, fleet vs private split, and charger utilisation assumptions."),
     ])

chat(key="C25", src="web", when="2026-01-10 22:10", name="Mock interview",
     turns=[
         U("take my mock HR interview for graduate analyst roles. ask one question at a time"),
         A("Let's start. Tell me about yourself."),
         U("I'm Lucía, chemistry graduate from Murcia, taught chemistry at a secondary school for 2 years, now a junior "
           "analyst at a tile maker and in the first year of a part-time Master in Finance. I build small apps on weekends..."),
         A("Good start. Tighten it to 60 seconds and end with why that leads to your target role. Next: why finance, "
           "and why now?"),
         U("I wanted to move from explaining numbers to deciding with them"),
         A("Nice line. Give one concrete example from your teaching job. Next question: what is your biggest weakness?"),
     ])

chat(key="C26", src="web", when="2026-04-14 20:00", name="Rutalia PM internship interview",
     turns=[
         U("got a PM intern interview at Rutalia (route planning startup for delivery fleets). what should I prepare",
           att=[("Rutalia JD - Product Intern.pdf", "Product Intern, Logistics. You will work on driver onboarding, the route planning engine and delivery tracking.")]),
         A("Prepare: 1) their flow - customer signs up, imports orders, routes are planned, drivers deliver, proof of "
           "delivery; 2) one product critique of their driver app; 3) metrics: on-time rate, cost per drop, failed "
           "first attempts; 4) how traffic and time-window data improve routes; 5) a product case like 'reduce "
           "failed deliveries'."),
         U("how would you improve their driver onboarding"),
         A("Pre-fill vehicle data from the plate, let drivers start with a practice route, and show a progress bar "
           "with a time estimate."),
     ])

# ---- Study notes --------------------------------------------------------------------------
chat(key="C27", src="web", when="2025-12-15 16:00", name="WACC and CAPM notes", project="Master Term 2",
     turns=[
         U("make me crisp exam notes on cost of capital: CAPM, beta, levering/unlevering, WACC"),
         A("Cost of equity (CAPM): Ke = Rf + beta x (Rm - Rf). Beta measures systematic risk. Unlevered beta = levered "
           "beta / (1 + (1-t) D/E); relever at the target capital structure. WACC = E/V x Ke + D/V x Kd x (1-t). "
           "Use market values, not book values. Common exam trap: using pre-tax Kd.",
           art=[("notes", "Cost of capital cheat sheet", "text/markdown", "## CAPM\nKe = Rf + beta (Rm - Rf)")]),
         U("one numerical with solution"),
         A("Rf 3%, beta 1.2, market premium 6%, Kd 5%, tax 25%, D/V 30%. Ke = 10.2%. WACC = 0.7x10.2 + 0.3x5x0.75 = 8.27%."),
     ])

chat(key="C28", src="web", when="2025-08-25 19:30", name="Marketing - STP and Nespresso case",
     turns=[
         U("explain STP with the nespresso case for my marketing class"),
         A("Segmentation: households that want café-quality espresso at home, offices, and gift buyers. Targeting: "
           "affluent urban households as the core. Positioning: a premium, almost luxury ritual, built with the "
           "Club membership, the boutiques and the 'What else?' campaign. When the patents on the pods ran out around "
           "2012, rivals sold compatible pods for less, and Nespresso answered with recycling, limited editions and "
           "the Vertuo system."),
     ])

chat(key="C29", src="web", when="2025-11-03 21:00", name="Operations numericals",
     turns=[
         U("ops mid term tomorrow. explain little's law, bottleneck and EOQ with one numerical each"),
         A("Little's law: inventory = throughput x flow time. A bank branch serves 60 customers/hour with 10 people "
           "in the queue -> average wait 10 minutes. Bottleneck: the step with the lowest capacity sets process "
           "capacity. EOQ = sqrt(2DS/H): D 12,000 units, S 50 euros per order, H 3 euros -> EOQ ~ 632 units."),
         U("what if holding cost is a percentage"),
         A("Then H = i x unit cost. With 20% and 15 euros per unit, H = 3 euros, same answer."),
     ])

chat(key="C30", src="web", when="2026-02-25 18:45", name="Monetary policy transmission",
     turns=[
         U("macro class: how does an ECB rate cut actually reach my parents' variable-rate home loan"),
         A("A cut in the deposit facility rate lowers the rates banks lend to each other at, and 12-month Euribor "
           "follows the expected path of those rates. Most variable home loans in Spain are Euribor plus a spread, "
           "reset once or twice a year on the review date, so the payment changes only then, using the Euribor of "
           "a month or two before. Fixed-rate loans don't change at all."),
     ])

chat(key="C31", src="web", when="2025-10-05 15:15", name="Hypothesis testing",
     turns=[
         U("i never understood p values. explain hypothesis testing with a simple example, then t test vs z test"),
         A("Suppose a churro stand claims average wait is 3 minutes. You sample 25 customers, mean 3.6, sd 1.2. "
           "H0: mean = 3. t = (3.6-3)/(1.2/5) = 2.5, df 24, p ~ 0.02. If alpha is 0.05, reject H0. The p value is the "
           "probability of seeing data this extreme if H0 were true. Use z when population sd is known or n is large."),
     ])

# ---- Emails -------------------------------------------------------------------------------
chat(key="C32", src="web", when="2025-09-10 23:20", name="Email to professor",
     turns=[
         U("write a short polite mail to prof asking for 2 day extension on strategy assignment, I had the flu",
           att=[("Assignment 2 - Strategy (1).docx", "Strategy Assignment 2: Porter's five forces analysis of the Spanish quick commerce industry. Draft by Lucía.")]),
         A("Subject: Request for a short extension - Strategy Assignment 2\n\nDear Professor, I have been unwell with "
           "the flu since Monday and could not complete Assignment 2 on quick commerce. I have attached my draft "
           "and request an extension of two days, to Friday. I can share a medical certificate. Regards, Lucía"),
     ])

chat(key="C33", src="web", when="2026-03-05 22:40", name="Untitled",
     turns=[
         U("need to reach out to a senior from my university who is now at a shipping company, for an internship "
           "referral. keep it short and not desperate"),
         A("Subject: Fellow alum - quick question about analyst roles\n\nHi Pablo, I'm a first-year Master in Finance "
           "student and saw you moved to the pricing team. I've been building small logistics projects and would love "
           "10 minutes to understand how the team works. If you think I'd be a fit, I'd be grateful for a referral. "
           "CV attached."),
         U("make it a linkedin message, 300 chars"),
         A("Hi Pablo, first-year Master in Finance here, same university. I build small logistics side projects and I'm "
           "keen on pricing roles in shipping. Could I take 10 minutes of your time this week? Would mean a lot."),
     ])

chat(key="C34", src="web", when="2026-05-20 11:10", name="Flat deposit refund",
     turns=[
         U("my casero is not returning my 900 euro fianza 2 months after I moved out. draft a firm message, and "
           "what can I do legally"),
         A("Message: 'Dear Sir, I left the flat on 18 March after giving the notice agreed in our contract. The "
           "deposit of 900 euros is still pending. Please transfer it by 31 May...' Legally: under the LAU he had one "
           "month to return it, after which it earns legal interest. Send a burofax, and if that fails, a claim "
           "under 2,000 euros needs no lawyer. Keep the contract, the handover photos and the bank receipts."),
     ])

# ---- Travel -------------------------------------------------------------------------------
chat(key="C35", src="web", when="2025-12-20 14:00", name="Lisbon trip plan",
     turns=[
         U("nos vamos 5 amigos a Lisboa del 27 al 31 de diciembre, budget 400 euros per person without the train. "
           "make an itinerary, we want to stay around Bairro Alto"),
         A("Day 1: arrive at Santa Apolónia, check in near Bairro Alto (hostels 30-45 euros a night in peak season), "
           "sunset at the Miradouro de Santa Catarina. Day 2: tram 28, Alfama and the castle. Day 3: Sintra by train, "
           "Pena Palace (book online). Day 4: Belém and pastéis de nata. Day 5: New Year's Eve at Praça do Comércio, "
           "book dinner early."),
         U("para el 31 ponemos 80 euros aparte para la fiesta, ajusta el resto"),
         A("Revised budget: stay 160, transport 30, food 100, activities 30, New Year's Eve 80 = 400."),
     ])

chat(key="C36", src="web", when="2026-06-01 09:30", name="Dolomites road trip",
     turns=[
         U("planning a dolomites road trip in late june from venice with 3 friends, in a rented fiat panda. is it ok?"),
         A("Late June is a good window: most high passes are open and huts start their season. A Panda can do it, but "
           "the hairpins on Passo Giau and Passo Fedaia are steep, so use low gears on the way down. Plan 7-8 days: "
           "Venice - Cortina (2 nights) - Passo Giau - Val Gardena via Passo Sella - Alpe di Siusi - Bolzano - Venice."),
         U("altitude sickness?"),
         A("Most roads stay under 2,300 m, so it is rare. Stay hydrated, take the cable cars up slowly, and don't "
           "sleep at a high hut on the first night."),
     ])

chat(key="C37", src="web", when="2026-07-25 17:20", name="Canada exchange documents",
     turns=[
         U("i got selected for a term exchange in montreal (aug-dec). do I need a visa for canada, what documents",
           att=[("Offer letter_exchange.pdf", "Exchange Programme Offer - Term 1, Aug to Dec 2026. Student: Lucía. Host: business school, Montreal.")]),
         A("A course of six months or less doesn't need a study permit, and as a Spanish citizen you don't need a "
           "visitor visa either: you apply online for an eTA (7 Canadian dollars) before flying. Carry the offer "
           "letter, proof of funds, return ticket and health insurance, because the border officer can ask. Quebec "
           "doesn't need a CAQ for stays under six months."),
     ])

# ---- One-offs -----------------------------------------------------------------------------
chat(key="C38", src="web", when="2025-07-12 20:10", name="Paella without a paella pan",
     turns=[
         U("piso de estudiantes, no tengo paellera. how do I make a paella valenciana in a normal frying pan"),
         A("Use the widest pan you have and keep the rice layer thin, about two fingers. Brown the chicken and rabbit, "
           "add the green beans and garrofó, then tomato and sweet paprika, water and saffron. Add bomba rice once "
           "it boils, spread it and don't stir again. Cook 18 minutes and let it rest. If the pan is small, make two "
           "batches instead of piling the rice."),
     ])

chat(key="C39", src="web", when="2026-01-28 19:00", name="",
     turns=[
         U("lentejas in the pressure cooker for 4 people, and I forgot to soak them"),
         A("Brown lentils don't need soaking. Sweat onion, garlic, carrot and green pepper, add sweet paprika and a "
           "chopped tomato, then 400 g of lentils, a chorizo and a potato in chunks, and cover with water by two "
           "fingers. Close the pressure cooker and cook 10-12 minutes once it whistles. Let the pressure drop on "
           "its own."),
     ])

chat(key="C40", src="web", when="2025-11-15 13:30", name="Catalan translation",
     turns=[
         U("translate this wedding invite to catalan, keep it formal and warm: 'With the blessings of our families, "
           "we invite you to the wedding of our daughter Núria with Pau on 12 December 2025 at Masia Can Roca, Girona.'"),
         A("Amb la benedicció de les nostres famílies, us convidem al casament de la nostra filla Núria amb en Pau, "
           "que se celebrarà el 12 de desembre de 2025 a la Masia Can Roca, Girona."),
     ])

chat(key="C41", src="web", when="2026-04-02 10:20", name="Untitled",
     turns=[
         U("autónomo vs sociedad limitada for a small family bakery with 2 partners, which is better"),
         A("For a small shop with no outside investors, staying autónomos (or a comunidad de bienes) has lower "
           "costs and simpler accounting. A sociedad limitada makes sense once profits pass roughly 40,000-60,000 "
           "euros a year, when corporate tax beats the income tax rates, or if you want to limit personal liability."),
     ])

chat(key="C42", src="web", when="2026-02-14 12:40", name="XLOOKUP with two conditions",
     turns=[
         U("excel: I need to look up price where region = Este and product = Pan de pueblo 1kg. vlookup can't do 2 conditions",
           att=[("Sales_Q3 final FINAL.xlsx", "Region | Product | Price\nEste | Pan de pueblo 1kg | 2.40\nNorte | Pan de pueblo 1kg | 2.35")]),
         A("=XLOOKUP(1, (A2:A500=\"Este\")*(B2:B500=\"Pan de pueblo 1kg\"), C2:C500) . The multiplication creates an array of "
           "1s where both conditions are true. In older Excel use INDEX/MATCH with the same array, entered with Ctrl+Shift+Enter."),
     ])

# ---- Other dev projects -------------------------------------------------------------------
PF = PROJ + "\\portfolio"
chat(key="C43", src="code", when="2025-05-10 16:00", cwd=PF, branch="main", summary="Portfolio site on Vercel with custom domain",
     turns=[
         U("make a simple personal portfolio site in next.js with my projects and a contact form, deploy to vercel"),
         A("I'll scaffold it with the App Router, a projects grid from a JSON file, and a contact form that posts to a "
           "route handler using Resend.",
           [W(PF + "\\app\\page.tsx", "export default function Home() { ... }"),
            W(PF + "\\data\\projects.json", '[{"name": "HumiLog", "desc": "Bathroom humidity logger over Bluetooth"}]'),
            B("npx vercel --prod", "Production: https://lucia-portfolio.example.com")]),
         U("connected my godaddy domain but it says invalid configuration"),
         A("Add an A record @ -> 76.76.21.21 and a CNAME www -> cname.vercel-dns.com in GoDaddy DNS, then wait for propagation."),
     ])

SP = PROJ + "\\splitpiso"
chat(key="C44", src="code", when="2026-01-05 22:15", cwd=SP, branch="main", summary="Flat expense splitter with minimal settlements",
     turns=[
         U("4 of us share a piso. make a small web app where we add expenses (who paid, split between whom) and it "
           "tells who owes whom with minimum number of transactions"),
         A("I'll do a Flask app with SQLite and a greedy settlement: compute net balances, then repeatedly match the "
           "largest debtor with the largest creditor.",
           [W(SP + "\\splitpiso\\settle.py", "def settle(balances):\n    debtors = ...\n    creditors = ..."),
            W(SP + "\\splitpiso\\app.py", "@app.post('/expense') ...")]),
         U("rent is split unequally, Diego has the bigger room"),
         A("Added share weights per expense, e.g. 1.3 for the big room.", [E(SP + "\\splitpiso\\settle.py", "share = amount / n", "share = amount * w / total_w")]),
     ])

chat(key="C45", src="code", when="2025-04-12 11:30", cwd="D:\\Photos", branch="",
     summary="Rename photos by EXIF date",
     turns=[
         U("I have 3000 photos from different phones with names like IMG_2034.JPG and 20240612_101010.jpg. rename all to "
           "date taken like 2024-06-12 10.10.10.jpg using exif"),
         A("Let me check one file's metadata first.", [R("D:\\Photos\\Asturias Trip 2024\\IMG_2034.JPG", "(image, EXIF DateTimeOriginal 2024:06:12 10:10:10)")]),
         A("I'll write rename_by_date.py using Pillow, with a dry run first, and falling back to file modified time "
           "when EXIF is missing (WhatsApp images strip it).",
           [W("D:\\Photos\\rename_by_date.py", "from PIL import Image\n..."),
            B("python rename_by_date.py --dry-run", "3012 files, 2870 with EXIF, 142 fallback to mtime, 9 name collisions")]),
     ])

RS = PROJ + "\\resume-scorer"
chat(key="C46", src="code", when="2026-08-28 01:30", cwd=RS, branch="main", summary="ATS resume keyword scorer",
     turns=[
         U("build a script that compares my resume with a job description and gives an ATS style match score and "
           "missing keywords"),
         A("I'll extract text with pypdf, extract skills and noun phrases from the JD, and score overlap with TF-IDF "
           "cosine plus an exact-keyword checklist.",
           [R(RS + "\\Resume_Lucia_v7 (2).pdf", "Lucía - Master in Finance candidate. Junior analyst, 1 year. Chemistry teacher, 2 years. Built HumiLog, PillPal..."),
            W(RS + "\\score.py", "def score(resume_text, jd_text): ...")]),
         U("it says 'sql' is missing but it's in my resume as SQL/PLSQL"),
         A("Tokeniser split on '/' wasn't happening. Fixed normalisation.", [E(RS + "\\score.py", "re.split(r'\\s+'", "re.split(r'[\\s/,]+'")]),
     ])

TB = PROJ + "\\piso-alert"
chat(key="C47", src="code", when="2026-04-25 18:00", cwd=TB, branch="main", summary="Flat listing alerts Telegram bot",
     turns=[
         U("rooms under 450 euros in Ruzafa are gone within an hour of being listed and I keep missing them. make a "
           "telegram bot that checks my saved search every 15 min and messages me when a new room shows up"),
         A("I'll use python-telegram-bot with a JobQueue, fetch the saved search page with requests and your session "
           "cookies, and diff the list of ads against a local JSON.",
           [W(TB + "\\bot.py", "app.job_queue.run_repeating(check_search, interval=900)"),
            W(TB + "\\.env.example", "TELEGRAM_TOKEN=\nSEARCH_URL=\nSESSION_COOKIE=")]),
         U("the site has a captcha on login now"),
         A("Then reuse the session cookie you copy from the browser and refresh it by hand when it expires; the bot "
           "messages you when the session dies."),
     ])

chat(key="C48", src="web", when="2025-06-02 23:00", name="Undo pushed commit",
     turns=[
         U("i pushed a commit with my api key in it to github. how do i undo"),
         A("First, revoke the key immediately; assume it's leaked. Then remove it from history: git reset --soft HEAD~1, "
           "remove the key, commit, and git push --force-with-lease. If it's older than the last commit, use git "
           "filter-repo. Add .env to .gitignore."),
     ])

chat(key="C49", src="web", when="2025-12-28 15:30", name="Stock screener in Google Sheets",
     turns=[
         U("make a stock screener in google sheets for the ibex 35: price, PE, 52 week high/low, and flag stocks 20% "
           "below the 52w high"),
         A("Use GOOGLEFINANCE(\"BME:\"&A2, \"price\"), \"pe\", \"high52\", \"low52\". Flag: =IF(B2 <= 0.8*D2, \"DIP\", \"\"). "
           "Add conditional formatting on the flag column."),
     ])

chat(key="C50", src="web", when="2026-06-25 21:30", name="Coffee subscription for offices",
     turns=[
         U("startup idea: monthly coffee and pastries subscription for small offices in valencia, delivered fresh twice "
           "a day. is the unit economics viable"),
         A("Per office of 20 people, 2 cups/day each, 22 days -> 880 cups. At 1.10 euros a cup revenue ~970 euros a "
           "month; cost ~0.45 a cup; delivery is the killer cost, so you need route density: ~15 offices per rider "
           "route to break even. Start with one business park."),
     ])

chat(key="C51", src="code", when="2026-11-20 20:00", cwd=U_HOME + "\\.claude", branch="", custom_title="global app rules",
     turns=[
         U("I keep repeating the same instructions in every project. write a global CLAUDE.md: use type hints, format "
           "with ruff, prefer pathlib over os.path, and keep functions short"),
         A("Here is a draft global CLAUDE.md with those four rules.",
           [W(U_HOME + "\\.claude\\CLAUDE.md", "## Coding rules for every project\n1. Type hints on public functions...\n2. Format with ruff...")]),
         U("add that commit messages are in the imperative mood"),
         A("Added rule 3.", [E(U_HOME + "\\.claude\\CLAUDE.md", "2. Format with", "3. Commit messages in the imperative mood...\n2. Format with")]),
     ])

chat(key="C52", src="web", when="2025-07-30 00:20", name="useEffect infinite loop",
     turns=[
         U("my react component keeps re-rendering forever and the api gets called 100 times a second",
           att=[("Dashboard.jsx", "useEffect(() => { fetchData().then(setData) }, [filters])\nconst filters = { city, month }")]),
         A("filters is a new object on every render, so the effect's dependency changes every time. Use the primitive "
           "values [city, month] as dependencies, or wrap filters in useMemo."),
     ])

chat(key="C53", src="web", when="2026-09-18 08:00", name="Vegetarian high protein diet",
     turns=[
         U("i'm 60 kg vegetarian, climbing 4 days a week. need 100g protein a day without whey if possible. I eat dairy "
           "but no eggs"),
         A("Sample day: breakfast 200g Greek yogurt + 30g nuts (24g); lunch a plate of garbanzos with spinach (18g) "
           "and a slice of fresh cheese (10g); afternoon 1 glass of milk + toast (10g); dinner tofu 150g with "
           "vegetables (22g) and a bowl of lentils (14g). Total ~100g."),
     ])

chat(key="C54", src="web", when="2026-11-05 22:00", name="Where to invest 300 a month",
     turns=[
         U("I'll get 1,200 euros a month during my internship. want to invest 300 a month. index fund vs savings "
           "account vs pension plan, also tax"),
         A("For a long horizon, a global index fund is the simplest, and in Spain you can switch between funds "
           "without paying tax (traspaso). A savings account is fine for the emergency fund. A pension plan lowers "
           "your taxable income today, but the yearly limit is 1,500 euros and the money is locked until retirement, "
           "so it pays off more once your salary is higher."),
     ])

# ---- The oldest chats ---------------------------------------------------------------------
chat(key="C56", src="web", when="2025-01-08 21:30", name="Personal interview prep",
     turns=[
         U("I have admission interviews for a part-time Master in Finance next month. 2 years teaching chemistry. "
           "help me answer 'why this master' and 'why should we select you'"),
         A("Why this master: connect your past (teaching teenagers to work with data and formulas), the gap (you want "
           "to make decisions with numbers, which needs finance, accounting and valuation), and the goal (analyst "
           "roles in industry). Why you: one specific achievement with numbers, plus your side projects as proof of "
           "initiative."),
         U("also essay topic practice: 'Will AI replace teachers'"),
         A("Structure: intro with a statistic, two points for, two against, a balanced conclusion about how the job changes."),
     ])

chat(key="C57", src="web", when="2025-01-21 23:00", name="",
     turns=[
         U("how do list comprehensions work in python? I'm learning from youtube and confused"),
         A("[expression for item in iterable if condition]. Example: squares = [x*x for x in range(10) if x % 2 == 0] "
           "gives [0, 4, 16, 36, 64]. It is the same as a for loop that appends to a list."),
         U("and dictionary comprehension"),
         A("{k: v for k, v in pairs}. Example: {name: len(name) for name in ['ana', 'raul']}."),
     ])

chat(key="C58", src="web", when="2025-02-09 18:00", name="Simple todo app in Flask",
     turns=[
         U("i want to build my first web app. a todo list in flask with sqlite. explain each step, I'm a beginner"),
         A("Step 1: pip install flask. Step 2: app.py with routes for list, add, delete. Step 3: an HTML template. "
           "Step 4: sqlite3 table todos(id, task, done).",
           art=[("todo", "app.py", "application/vnd.ant.code", "from flask import Flask, render_template, request, redirect\napp = Flask(__name__)")]),
         U("it says TemplateNotFound: index.html"),
         A("Flask looks in a folder named 'templates' next to app.py. Move index.html into templates/."),
     ])

GS = U_HOME + "\\Documents\\gastos"
chat(key="C59", src="code", when="2025-03-20 22:45", cwd=GS, branch="",
     turns=[
         U("make a small python cli to track my daily gastos in a csv. add, list by month, total by category"),
         A("Created gastos.py with argparse subcommands add, list and summary.",
           [W(GS + "\\gastos.py", "import argparse, csv\n..."),
            B("python gastos.py add 4.50 food 'café y tostada'", "Added: 2025-03-20 food 4.50")]),
         U("make the summary show a bar using # characters"),
         A("Done.", [E(GS + "\\gastos.py", "print(cat, total)", "print(f'{cat:10} {total:8.2f} ' + '#' * int(total / 5))")]),
     ])

chat(key="C60", src="web", when="2025-02-03 07:50", name="Untitled",
     turns=[
         U("summarize this for a class debate, key facts only",
           att=[("EU AI Act summary.pdf", "Bans social scoring and untargeted facial image scraping from February 2025. Obligations for general-purpose AI models from August 2025. Fines up to 35 million euros or 7% of worldwide turnover.")]),
         A("Key points: the first bans (social scoring, untargeted scraping of faces) apply from February 2025; "
           "general-purpose AI models have duties from August 2025; most high-risk rules follow in 2026-27; fines "
           "reach 35 million euros or 7% of worldwide turnover. Debate angles: protection of rights vs slowing "
           "European AI companies."),
     ])

chat(key="C62", src="web", when="2026-03-18 23:30", name="Laptop slow",
     turns=[
         U("mi laptop va lentísimo, windows 11, 8gb ram. tarda 5 minutos en arrancar. qué hago"),
         A("Task Manager > Startup apps: disable everything you don't need (OneDrive, Teams, game launchers). Check disk "
           "usage; if it's an HDD at 100%, an SSD upgrade is the single biggest fix (40-60 euros). Also run 'sfc /scannow' "
           "and remove bloatware."),
         U("ya puse el SSD, ahora arranca en 20 segundos"),
         A("Great!"),
     ])

# ---- Near-duplicate distractors -----------------------------------------------------------
chat(key="C63", src="web", when="2025-10-30 23:55", name="Subtitles drifting out of sync",
     turns=[
         U("why do the subtitles on the series I downloaded start in sync and end up 3 seconds late, and some files "
           "have two languages mixed in one track?"),
         A("A slow drift usually comes from a frame rate mismatch: the subtitles were timed for a 23.976 fps release "
           "and your video runs at 25 fps, so every minute the gap grows. A constant delay is fixed with VLC's H and "
           "J keys; a drift needs re-timing in Subtitle Edit (Synchronization > Change frame rate). Two languages in "
           "one track means it was made for learners; players can't split it."),
         U("so no setting in windows for this?"),
         A("No, Windows can't change it because the timing is in the subtitle file. You fix the file once and keep it "
           "next to the video with the same name."),
     ])

chat(key="C64", src="web", when="2026-03-02 21:20", name="Valuing a loss making startup",
     turns=[
         U("how do you value a company that is still burning cash, like a quick commerce startup? a normal DCF "
           "gives negative value"),
         A("Options: 1) DCF with an explicit path to steady-state margins (forecast 10+ years, so most value sits in "
           "the terminal value); 2) relative valuation using EV/Revenue or EV/GMV multiples of peers; 3) "
           "scenario-weighted valuation (bull/base/bear with probabilities). Be explicit about unit economics per "
           "order and when contribution margin turns positive."),
     ])

chat(key="C65", src="web", when="2025-08-30 22:40", name="Freight marketplace interview",
     turns=[
         U("interview with a freight marketplace for a product analyst role. how does it work end to end and how do "
           "they make money if posting a load is free"),
         A("Flow: a shipper posts a load -> carriers see it on the board and bid -> the shipper accepts -> the carrier "
           "picks up, tracking runs in the app -> proof of delivery -> payment. With free posting, they earn from "
           "carrier subscriptions, a fee on quick pay (paying the carrier in 2 days instead of 60), insurance, fuel "
           "cards and premium visibility for loads."),
         U("what metrics would a PM track"),
         A("Fill rate, time to cover a load, share of repeat carriers, empty kilometres, and disputes per 100 loads."),
     ])

chat(key="C66", src="code", when="2026-10-20 22:00", cwd=HORNO, branch="main", summary="Export customer statements to PDF and CSV",
     turns=[
         U("la gestoría wants a monthly PDF statement for each customer, and a CSV they can import in their "
           "accounting software. add both export buttons"),
         A("I'll add a PDF export with WeasyPrint from the existing statement template, and a CSV export in the column "
           "layout their software expects.",
           [W(HORNO + "\\horno\\export_pdf.py", "def statement_pdf(customer_id, month): ..."),
            W(HORNO + "\\horno\\export_csv.py", "def to_accounting_csv(entries): ...  # fecha;cuenta;debe;haber"),
            B("python -m horno.export_pdf --customer 12 --month 2026-09", "wrote exports/Bar Paco - Sep 2026.pdf")]),
         U("weasyprint no se instala en windows, GTK error"),
         A("WeasyPrint needs GTK on Windows. Simpler: switch to xhtml2pdf, which is pure Python.",
           [E(HORNO + "\\horno\\export_pdf.py", "from weasyprint import HTML", "from xhtml2pdf import pisa")]),
     ])

chat(key="C67", src="web", when="2026-09-25 17:45", name="WhatsApp Business API pricing",
     turns=[
         U("cuánto cuesta la api de whatsapp business en España? se paga por mensaje?"),
         A("Meta charges per template message by category: marketing is the most expensive, utility and authentication "
           "are cheaper, and service conversations (replies within 24 hours of a customer message) are free. Rates "
           "for Spain are a few cents per message; check Meta's current rate card. A provider like Twilio adds its "
           "own fee on top, but you can use the Cloud API directly."),
     ])

chat(key="C68", src="web", when="2026-07-15 11:00", name="Letter to the bank in Spanish",
     turns=[
         U("papá needs a formal letter to the bank in spanish asking for a card terminal for the shop"),
         A("Estimado/a director/a de la oficina: Por medio de la presente, como titular de la cuenta del negocio Horno "
           "Moreno, solicito la instalación de un terminal de pago con tarjeta (TPV) en nuestro establecimiento. "
           "Quedo a la espera de las condiciones del banco. Atentamente, ..."),
     ])

chat(key="C69", src="web", when="2025-05-25 08:15", name="Interrail seat reservations",
     turns=[
         U("how to actually get an interrail seat reservation on the paris-barcelona TGV, it's always sold out"),
         A("Interrail holders get only a small quota of seats on French high-speed trains. Book the reservation as "
           "soon as sales open, about 3-4 months ahead, on the SNCF site with the pass number, or split the trip via "
           "a regional train to the border and a Spanish train from Figueres."),
     ])

chat(key="C70", src="code", when="2026-06-05 19:40", cwd=REC, branch="main", summary="Encrypt provider API keys in settings",
     turns=[
         U("recetario settings page: let me paste my api keys for each nutrition provider. don't store them in plain text"),
         A("I'll store keys with the OS keychain via the keyring library (Windows Credential Manager, macOS Keychain) "
           "and only keep the provider name in config.toml.",
           [W(REC + "\\recetario\\secrets.py", "import keyring\ndef set_key(provider, key): keyring.set_password('recetario', provider, key)"),
            W(REC + "\\web\\settings.html", "<form id=keys>...</form>")]),
         U("show only last 4 chars after saving"),
         A("Done: the settings page now shows ...a9F2.", [E(REC + "\\web\\settings.html", "value=key", "value=mask(key)")]),
     ])

# ---- claude.ai project (knowledge files) --------------------------------------------------
PROJECTS = [
    {"key": "C55", "name": "Master Term 2", "description": "Corporate finance, marketing and strategy notes for term 2",
     "when": "2025-10-01 10:00",
     "docs": [("Term 2 syllabus.pdf", "Corporate Finance: capital budgeting, cost of capital, valuation (DCF, relative). "
               "Marketing Management II. Strategic Management."),
              ("Valuation lecture notes - Prof.pdf", "Free cash flow to firm, terminal value, Gordon growth model, "
               "relative valuation using EV/EBITDA multiples.")]},
]

# --------------------------------------------------------------------------- writers


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _encode(cwd: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in cwd)


def _expand(spec: dict) -> List[dict]:
    turns = list(spec["turns"])
    if spec.get("long"):
        rng = random.Random(spec["key"])
        turns += spec["long"](rng)
    turns += spec.get("tail", [])
    return turns


def _write_code(spec: dict, projects_root: Path) -> str:
    key = spec["key"]
    sid = cid(key)
    cwd = spec["cwd"]
    folder = projects_root / _encode(cwd)
    folder.mkdir(parents=True, exist_ok=True)
    t = datetime.strptime(spec["when"], "%Y-%m-%d %H:%M")
    rng = random.Random("ts" + key)
    lines: List[str] = []
    parent: Optional[str] = None
    n = 0

    def emit(obj: dict) -> None:
        nonlocal parent, n, t
        n += 1
        t += timedelta(seconds=rng.randint(8, 150))
        u = str(uuid.uuid5(NS, f"{key}:{n}"))
        base = {"parentUuid": parent, "isSidechain": False, "userType": "external", "cwd": cwd,
                "sessionId": sid, "version": "2.0.31", "gitBranch": spec.get("branch", ""),
                "uuid": u, "timestamp": _ts(t)}
        base.update(obj)
        lines.append(json.dumps(base, ensure_ascii=False))
        parent = u

    tid = 0
    for turn in _expand(spec):
        r = turn["r"]
        if r == "u":
            emit({"type": "user", "message": {"role": "user", "content": turn["text"]}})
        elif r == "a":
            content = []
            if n % 5 == 1:
                content.append({"type": "thinking", "thinking": "Let me think about the cleanest approach.", "signature": "x"})
            content.append({"type": "text", "text": turn["text"]})
            results = []
            for name, inp, res in turn["tools"]:
                tid += 1
                tu = f"toolu_{key}_{tid:03d}"
                content.append({"type": "tool_use", "id": tu, "name": name, "input": inp})
                results.append((tu, res))
            emit({"type": "assistant", "message": {"id": f"msg_{key}_{n}", "role": "assistant",
                                                   "model": "claude-sonnet-4-5", "content": content}})
            for tu, res in results:
                emit({"type": "user", "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": tu, "content": res}]}})
        elif r == "q":
            emit({"type": "attachment", "attachment": {"type": "queued_command", "prompt": turn["text"]}})
        elif r == "f":
            emit({"type": "attachment", "attachment": {"type": "file", "filename": turn["path"], "content": {}}})
        elif r == "cmd":
            emit({"type": "user", "isMeta": True, "message": {"role": "user", "content":
                  "Caveat: The messages below were generated by the user while running local commands."}})
            emit({"type": "user", "message": {"role": "user", "content":
                  f"<command-name>{turn['name']}</command-name>\n<command-message>{turn['name'][1:]}</command-message>\n<command-args></command-args>"}})
    if spec.get("summary"):
        lines.append(json.dumps({"type": "summary", "summary": spec["summary"], "leafUuid": parent}))
    if spec.get("custom_title"):
        lines.append(json.dumps({"type": "custom-title", "customTitle": spec["custom_title"], "sessionId": sid}))
    (folder / f"{sid}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    for i, text in enumerate(spec.get("sub", []), 1):
        sub = folder / sid / "subagents"
        sub.mkdir(parents=True, exist_ok=True)
        sl = [
            json.dumps({"type": "user", "isSidechain": True, "sessionId": sid, "agentId": f"a{i}", "cwd": cwd,
                        "timestamp": _ts(t), "message": {"role": "user", "content": "Research task for the main agent."}}),
            json.dumps({"type": "assistant", "isSidechain": True, "sessionId": sid, "agentId": f"a{i}", "cwd": cwd,
                        "timestamp": _ts(t), "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}),
        ]
        (sub / f"agent-a{i}.jsonl").write_text("\n".join(sl) + "\n", encoding="utf-8")
    return f"cc:{sid}"


def _web_conv(spec: dict) -> dict:
    key = spec["key"]
    c_id = cid(key)
    t = datetime.strptime(spec["when"], "%Y-%m-%d %H:%M")
    start = t
    rng = random.Random("ts" + key)
    msgs = []
    for i, turn in enumerate(_expand(spec)):
        t += timedelta(seconds=rng.randint(15, 240))
        mid = str(uuid.uuid5(NS, f"{key}:m{i}"))
        if turn["r"] == "u":
            m = {"uuid": mid, "sender": "human", "created_at": _ts(t), "updated_at": _ts(t),
                 "text": turn["text"], "content": [{"type": "text", "text": turn["text"]}],
                 "attachments": [{"file_name": n, "file_size": len(x) * 7 + 1000,
                                  "file_type": n.rsplit(".", 1)[-1], "extracted_content": x}
                                 for n, x in turn["att"] if x],
                 "files": [{"file_name": n} for n, x in turn["att"] if not x] + [{"file_name": n} for n in turn["files"]]}
            if i % 4 == 2:  # older export shape: text only, no content blocks
                del m["content"]
        else:
            content = [{"type": "text", "text": turn["text"]}]
            for aid, title, typ, body in turn["art"]:
                content.append({"type": "tool_use", "name": "artifacts", "input": {
                    "id": aid, "type": typ, "title": title, "command": "create", "content": body}})
                content.append({"type": "tool_result", "name": "artifacts", "content": [{"type": "text", "text": "OK"}]})
            for path, body in turn["cf"]:
                content.append({"type": "tool_use", "name": "create_file", "input": {
                    "description": "Creating file", "path": path, "file_text": body}})
            m = {"uuid": mid, "sender": "assistant", "created_at": _ts(t), "updated_at": _ts(t),
                 "text": turn["text"], "content": content, "attachments": [], "files": []}
        msgs.append(m)
    conv = {"uuid": c_id, "name": spec.get("name", ""), "summary": "",
            "created_at": _ts(start), "updated_at": _ts(t),
            "account": {"uuid": "acc-0001"}, "chat_messages": msgs}
    if spec.get("project"):
        conv["project"] = {"uuid": cid("project:" + spec["project"]), "name": spec["project"]}
    return conv



# --------------------------------------------------------------------------- background chats
# A real two-year history has hundreds of everyday chats. These are generated from
# templates (deterministically) and are never the target of a query; they compete with
# the hand-written chats on common words (catalan, app, interview, extension, trip, budget,
# invest, email, python...) so that ranking, not mere matching, decides the score.

_CONCEPTS = {
    "NPV": "Net present value is the sum of discounted cash flows minus the initial investment; accept if positive.",
    "IRR": "IRR is the discount rate at which NPV is zero; compare it with the hurdle rate.",
    "payback period": "Payback is the time to recover the initial investment from cash inflows; it ignores time value.",
    "Porter's five forces": "Rivalry, threat of new entrants, substitutes, buyer power and supplier power.",
    "BCG matrix": "Stars, cash cows, question marks and dogs by market growth and relative share.",
    "price elasticity": "Percentage change in quantity demanded divided by percentage change in price.",
    "Black-Scholes": "Prices a European option from spot, strike, volatility, time and the risk-free rate.",
    "current ratio and quick ratio": "Current assets over current liabilities; quick ratio excludes inventory.",
    "working capital cycle": "Inventory days plus receivable days minus payable days.",
    "bullwhip effect": "Small swings in retail demand become large swings upstream in orders.",
    "Six Sigma": "DMAIC: define, measure, analyse, improve, control; 3.4 defects per million.",
    "balanced scorecard": "Financial, customer, internal process and learning and growth perspectives.",
    "Ansoff matrix": "Market penetration, market development, product development, diversification.",
    "Nash equilibrium": "No player gains by changing strategy alone, as in the prisoner's dilemma.",
    "R-squared": "Share of variance in the dependent variable explained by the regression.",
    "break-even analysis": "Fixed costs divided by contribution margin per unit.",
    "Herzberg two factor theory": "Hygiene factors prevent dissatisfaction; motivators create satisfaction.",
    "operating leverage": "Percentage change in EBIT divided by percentage change in sales.",
    "customer lifetime value": "Average margin per period times expected lifetime, discounted.",
    "comparative advantage": "Specialise where your opportunity cost is lowest, then trade.",
    "inventory turnover": "Cost of goods sold divided by average inventory.",
    "PESTLE analysis": "Political, economic, social, technological, legal and environmental factors.",
}
_COURSES = ["finance", "strategy", "economics", "operations", "marketing", "OB", "stats"]

_ERRORS = [
    ("python", "ModuleNotFoundError: No module named 'pandas'", "Install it in the same interpreter: py -m pip install pandas."),
    ("python", "UnicodeDecodeError: 'charmap' codec can't decode byte 0x9d", "Open the file with encoding='utf-8'; Windows defaults to cp1252."),
    ("python", "KeyError: 'date'", "The column name has a trailing space; strip df.columns first."),
    ("python", "SettingWithCopyWarning in pandas", "Use .loc on the original frame or call .copy() on the slice."),
    ("javascript", "TypeError: Cannot read properties of undefined (reading 'map')", "The data isn't loaded on first render; default it to []."),
    ("javascript", "blocked by CORS policy: No 'Access-Control-Allow-Origin'", "Enable CORS on the server or proxy the request in dev."),
    ("kotlin", "lateinit property adapter has not been initialized", "Initialise the adapter in onCreate before using it, or make it lazy."),
    ("sql", "ambiguous column name: id", "Prefix the column with the table alias, e.g. o.id."),
    ("git", "merge conflict in README.md", "Edit the file to keep the right lines, remove the markers, then git add and commit."),
    ("npm", "npm ERR! ERESOLVE unable to resolve dependency tree", "Retry with --legacy-peer-deps or align the React versions."),
    ("flask", "405 Method Not Allowed on form submit", "Add methods=['GET', 'POST'] to the route."),
    ("java", "java.lang.OutOfMemoryError: Java heap space", "Increase -Xmx or stream the file instead of loading it whole."),
]

_TRIPS = ["Granada", "Seville", "Picos de Europa", "Mallorca", "Porto", "San Sebastián", "Menorca", "Cádiz",
          "Salamanca", "Galicia coast", "Ronda", "Toledo", "Cuenca", "Algarve", "Pyrenees", "Tenerife"]
_MONTHS = ["January", "March", "April", "May", "August", "October", "November"]

_DISHES = ["tortilla de patatas", "gazpacho", "fabada", "arroz al horno", "croquetas", "pisto", "salmorejo",
           "fideuà", "patatas bravas", "crema catalana", "egg-free banana bread", "arroz con leche", "migas", "cocido"]

_CATALAN_SENTENCES = ["a thank you note for my school teacher", "a birthday wish for my iaia", "a notice for our "
                      "neighbours' meeting on Sunday", "an Instagram caption for Fallas photos", "a condolence message "
                      "for a neighbour", "a get well soon message for my uncle"]

_WRITING = [("an email to club members about the university fest", "Subject: Volunteers needed for the fest..."),
            ("a cover letter for a consulting internship", "Dear Hiring Team, I am a first-year Master in Finance student..."),
            ("a LinkedIn post about finishing my first term", "Term 1 done. Three things I learned..."),
            ("a thank you email after my interview", "Thank you for taking the time to speak with me today..."),
            ("an apology to my project group for missing the meeting", "Hi all, sorry I missed yesterday's meeting..."),
            ("a SOP paragraph about leadership", "As head of the chemistry department's science fair I led..."),
            ("a message to my residence manager about the hot water", "Dear Sir, the 3rd floor has had no hot water..."),
            ("a farewell speech for my manager at the old job", "When I joined the team two years ago...")]

_CASES = ["how many umbrellas are sold in Madrid in a year", "how many pizzas are delivered in Barcelona on a Saturday",
          "how many coffees are sold at Valencia station daily", "market size of gym memberships in Seville",
          "profits of a regional airline are falling, why", "a cement company's margins dropped 5 points",
          "should a hospital chain enter smaller cities", "market entry for a Korean skincare brand in Spain",
          "a language academy wants to go online", "a dairy cooperative wants to launch ice cream"]

_FINANCE = ["should I get my first credit card as a student", "how to file the renta for internship income",
            "health insurance for parents above 55", "term life insurance vs unit-linked", "gold ETF vs physical gold",
            "how big should my emergency fund be", "is a term deposit better than a bond fund now", "how does a credit score work"]

_DIFFS = [("virus", "bacteria"), ("RAM", "ROM"), ("a SEPA transfer", "an instant transfer and Bizum"), ("IBEX 35", "Euro Stoxx 50"),
          ("GDP", "GNP"), ("TCP", "UDP"), ("an LLM", "a search engine"), ("weather", "climate"), ("CV", "resume"), ("Git", "GitHub")]

_MIXED = ["la batería del móvil dura nada", "el wifi se desconecta todo el rato",
          "antes de los exámenes no duermo", "quiero empezar en el gimnasio, soy beginner", "cada cuántos km hay que revisar la moto",
          "cómo mejoro mi english speaking", "la comida de la residencia es malísima, qué como", "cómo subo mi typing speed",
          "el pc va con lag en los juegos", "me da miedo hacer presentaciones"]

_SHEETS = ["pivot table by month", "SUMIFS with dates", "remove duplicates but keep latest", "INDEX MATCH",
           "conditional formatting for overdue dates", "split full name into first and last", "dropdown list in Google Sheets"]

_SCRIPTS = [("merge all PDFs in a folder into one", "merge_pdfs.py"), ("download my university timetable and add it to google calendar", "timetable_to_gcal.py"),
            ("scrape live football scores and notify me", "football_score.py"), ("convert all csv files to excel", "csv_to_xlsx.py"),
            ("compress images in a folder under 200kb", "compress_images.py"), ("back up my Documents folder to an external drive", "backup.py"),
            ("track Amazon price drops for a laptop", "price_tracker.py"), ("solve leetcode two sum and explain", "two_sum.py"),
            ("make a pomodoro timer in the terminal", "pomodoro.py"), ("generate attendance percentage from the portal export", "attendance.py"),
            ("build a word counter chrome extension for essays", "manifest.json"), ("make a dark mode toggle extension for any site", "manifest.json"),
            ("android app that reminds me to drink water", "MainActivity.kt"), ("a step counter android widget", "StepWidget.kt"),
            ("quiz app in react for my students", "App.jsx"), ("a discord bot for our study group", "bot.py")]

def _noise_specs(n: int, seed: int = 2025) -> List[dict]:
    rng = random.Random(seed)
    start = datetime(2025, 1, 5)
    span = (datetime(2026, 11, 30) - start).total_seconds()
    pools: Dict[str, list] = {}

    def draw(name: str, items) -> object:
        """Sample without replacement; reshuffle only once a pool is used up."""
        if not pools.get(name):
            pools[name] = list(items)
            rng.shuffle(pools[name])
        return pools[name].pop()

    kinds = (["concept"] * 4 + ["trip"] * 2 + ["error"] * 2 + ["script"] * 2 +
             ["dish", "catalan", "writing", "case", "finance", "diff", "mixed", "sheets"])
    specs = []
    for i in range(n):
        key = f"N{i:03d}"
        when = (start + timedelta(seconds=rng.random() * span)).strftime("%Y-%m-%d %H:%M")
        kind = rng.choice(kinds)
        src, name, cwd, summary = "web", "", "", None
        if kind == "concept":
            c, course = draw("concept", [(c, k) for c in _CONCEPTS for k in _COURSES])
            expl = _CONCEPTS[c]
            name = f"{c} explained"
            turns = [U(f"explain {c} simply for my {course} quiz tomorrow"), A(expl + " Example: " + rng.choice(
                ["a project costing 200,000 euros", "a consumer goods company", "a scooter maker", "an edtech startup"]) + "."),
                U("one practice question?"), A(f"Here is a short practice question on {c} with the answer worked out.")]
        elif kind == "error":
            lang, err, fix = draw("error", _ERRORS)
            if rng.random() < 0.5:
                src = "code"
                cwd = PROJ + "\\" + rng.choice(["scratch", "uni-assignments", "leetcode", "dsa-practice"])
                summary = f"Fix {lang} error" if rng.random() < 0.6 else None
                turns = [U(f"getting this error: {err}"), A(fix, [B("python main.py" if lang == "python" else "npm run dev", "ok")])]
            else:
                name = f"{lang} error help"
                turns = [U(f"{lang}: {err}. what does this mean"), A(fix)]
        elif kind == "trip":
            place, month = draw("trip", [(p, m) for p in _TRIPS for m in _MONTHS])
            days, budget = rng.randint(3, 7), rng.choice([8, 10, 12, 20, 25])
            name = f"{place} trip"
            turns = [U(f"plan a {days} day trip to {place} in {month} with friends, budget {budget * 50} euros each"),
                     A(f"Day 1: arrive and settle in. Day 2: local sightseeing and food. ... Stay in hostels or homestays to "
                       f"keep it under {budget * 50} euros including travel. {month} weather: carry layers."),
                     U("best way to reach?"), A("Overnight train or bus is cheapest; book 3-4 weeks early.")]
        elif kind == "dish":
            d = draw("dish", _DISHES)
            name = rng.choice([d.capitalize() + " recipe", "", "Untitled"])
            turns = [U(rng.choice([f"how to make {d} for 2 people", f"cómo se hace {d}, método fácil"])),
                     A(f"Ingredients and steps for {d}: prep 10 minutes, cook 20 minutes, adjust salt and chilli to taste.")]
        elif kind == "catalan":
            s = draw("catalan", _CATALAN_SENTENCES)
            name = "Catalan translation" if rng.random() < 0.5 else ""
            turns = [U(f"write {s} in catalan"), A("Aquí tens el missatge: ... (Catalan text, warm and simple)")]
        elif kind == "writing":
            what, body = draw("writing", _WRITING)
            name = rng.choice(["", "Untitled", "Draft " + what.split(" ")[1]])
            turns = [U(f"write {what}, keep it short"), A(body + " ..."), U("make it less formal"), A("Here's a lighter version.")]
        elif kind == "case":
            c = draw("case", _CASES)
            name = "Case practice"
            turns = [U(f"case interview practice: {c}. let me structure first"), A("Good. Start with a clarifying question, "
                     "then segment the population or the revenue and cost drivers, and sanity-check the final number."),
                     U("here's my structure: segments by income and usage"), A("Solid. Add a sanity check against a known figure.")]
        elif kind == "finance":
            f = draw("finance", _FINANCE)
            name = f[0].upper() + f[1:]
            turns = [U(f), A("It depends on your income, goals and tax regime. Short answer: keep it simple, avoid products "
                                "that mix insurance and investment, and read the fee structure.")]
        elif kind == "diff":
            a, b = draw("diff", _DIFFS)
            name = rng.choice(["Untitled", "", f"{a} vs {b}"])
            turns = [U(f"difference between {a} and {b}"), A(f"In short, {a} and {b} differ in purpose and scope; here are 4 points.")]
        elif kind == "mixed":
            h = draw("mixed", _MIXED)
            name = ""
            turns = [U(h + ", qué hago"), A("Prueba unos pasos simples: ... En una semana notarás la diferencia."), U("vale, gracias")]
        elif kind == "sheets":
            s = draw("sheets", _SHEETS)
            name = f"Excel: {s}"
            turns = [U(f"excel how to do {s}"), A("Use a helper column, then the formula below; drag it down.")]
        else:  # script
            task, fname = draw("script", _SCRIPTS)
            src = "code"
            proj = fname.split(".")[0].replace("_", "-")
            cwd = PROJ + "\\" + proj
            summary = task[0].upper() + task[1:] if rng.random() < 0.6 else None
            turns = [U(f"{task}"), A(f"Created {fname}.", [W(cwd + "\\" + fname, "# generated\n...")]),
                     U("works, thanks"), A("Glad it works.")]
        spec = {"key": key, "src": src, "when": when, "turns": turns, "name": name, "noise": True}
        if src == "code":
            spec.update(cwd=cwd, branch="main", summary=summary)
        specs.append(spec)
    return specs


DEFAULT_NOISE = 250


def build(root: Path, noise: int = DEFAULT_NOISE) -> Dict:
    """Write the corpus under root/home and return the key -> index-id map.

    noise: number of generated background chats added to the ~70 hand-written ones.
    """
    root = Path(root)
    home = root / "home"
    projects_root = home / ".claude" / "projects"
    projects_root.mkdir(parents=True, exist_ok=True)
    downloads = home / "Downloads"
    downloads.mkdir(parents=True, exist_ok=True)

    ids: Dict[str, str] = {}
    titles: Dict[str, str] = {}
    dates: Dict[str, str] = {}
    convs = []
    for spec in CHATS + _noise_specs(noise):
        key = spec["key"]
        dates[key] = spec["when"]
        if spec["src"] == "code":
            ids[key] = _write_code(spec, projects_root)
            titles[key] = spec.get("custom_title") or spec.get("summary") or spec["turns"][0]["text"][:90]
        else:
            convs.append(_web_conv(spec))
            ids[key] = f"web:{cid(key)}"
            titles[key] = spec.get("name") or spec["turns"][0]["text"][:90]

    projects = []
    for p in PROJECTS:
        pid = cid("project:" + p["name"])
        ts = _ts(datetime.strptime(p["when"], "%Y-%m-%d %H:%M"))
        projects.append({"uuid": pid, "name": p["name"], "description": p["description"], "is_private": True,
                         "created_at": ts, "updated_at": ts,
                         "docs": [{"uuid": cid(p["key"] + n), "filename": n, "content": x, "created_at": ts}
                                  for n, x in p["docs"]]})
        ids[p["key"]] = f"proj:{pid}"
        titles[p["key"]] = p["name"]
        dates[p["key"]] = p["when"]

    z = downloads / EXPORT_NAME
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("conversations.json", json.dumps(convs, ensure_ascii=False))
        zf.writestr("projects.json", json.dumps(projects, ensure_ascii=False))
        zf.writestr("users.json", json.dumps([{"uuid": "acc-0001", "full_name": "Lucía"}]))
    with zipfile.ZipFile(downloads / "Asturias photos.zip", "w") as zf:
        zf.writestr("readme.txt", "not a claude export")
    return {"home": home, "export": z, "ids": ids, "titles": titles, "dates": dates}


def stats(noise: int = DEFAULT_NOISE) -> dict:
    n_msgs = {s["key"]: len(_expand(s)) for s in CHATS}
    return {"core_chats": len(CHATS) + len(PROJECTS), "noise_chats": noise, "turns": n_msgs}


if __name__ == "__main__":
    import sys
    import tempfile

    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp())
    info = build(out)
    s = stats()
    print(f"wrote {s['core_chats']} core + {s['noise_chats']} background chats under {info['home']}")
    for k, v in sorted(s["turns"].items()):
        print(k, v, info["titles"][k][:70])
