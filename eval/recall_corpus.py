"""A large made-up chat history with known answers, for measuring keyword recall.

Everything here is invented and generated from a fixed seed, so the corpus is the same on
every machine. It is a separate benchmark from `corpus.py` / `queries.py` (the 171
hand-written queries): this one is about the owner's main use, "I type one or two words I
half remember and the right old chat should be at or near the top".

Shape of the history (one fictional person, months of use):
  - Claude Code sessions (JSONL transcripts, some with long Write tool calls), Claude Code
    prompt history for deleted transcripts (history.jsonl), and a claude.ai export zip
    (conversations.json with attachments and code, projects.json with knowledge files);
  - several coding projects with recurring names, stock research, travel, cover letters,
    recipes, hardware fixes, money, Hinglish chats, study notes;
  - 5 to 200 messages per chat; long chats that change topic half way; many chats with the
    same title ("Fix the build", "Untitled", "New chat").

Each query plants one "needle" (a word, identifier, number or error message) in one target
chat, plus decoys where the class needs them, and the builder checks that no other chat
holds all the query's words. 14 query classes, `per_class` queries each (24 by default).

`build(root, core=400, extra=0, per_class=24)` writes root/home/... and returns
{"home", "ids": {key: index id}, "queries": [...], "chats": n, "messages": n}.
`extra` adds that many background chats (no needles) to test ranking at scale.
"""

from __future__ import annotations

import json
import random
import re
import uuid
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from eval.corpus import A, B, U, W, _web_conv, _write_code

SEED = 20261202
NS = uuid.UUID("1b9e7a52-0000-4000-8000-00000000beef")
EXPORT_NAME = "data-2026-11-30-08-00-00.zip"
START = datetime(2025, 1, 5)
END = datetime(2026, 11, 28)

# --------------------------------------------------------------------------- filler vocabulary

PROJECTS = {  # recurring coding projects: name -> (cwd, stack words, file names)
    "kestrel": ("C:\\Users\\alex\\code\\kestrel", ["Flask", "endpoint", "Postgres", "migration", "blueprint"],
                ["app.py", "models.py", "routes.py", "requirements.txt", "config.py"]),
    "tidepool": ("C:\\Users\\alex\\code\\tidepool", ["Android", "Kotlin", "Room", "Gradle", "notification"],
                 ["MainActivity.kt", "build.gradle", "AlarmWorker.kt", "AndroidManifest.xml"]),
    "lumen": ("/Users/alex/code/lumen", ["React", "Vite", "chart", "dashboard", "component"],
              ["App.jsx", "Chart.jsx", "vite.config.js", "package.json", "index.css"]),
    "orchard": ("/Users/alex/code/orchard", ["Rust", "cargo", "CLI", "crate", "clap"],
                ["main.rs", "Cargo.toml", "cli.rs", "lib.rs"]),
    "quillpad": ("C:\\Users\\alex\\code\\quillpad", ["Electron", "notes", "markdown", "IPC", "preload"],
                 ["main.js", "preload.js", "renderer.js", "package.json"]),
    "ferrybot": ("C:\\Users\\alex\\code\\ferrybot", ["Discord", "bot", "slash command", "Python", "asyncio"],
                 ["bot.py", "commands.py", "settings.toml", "Dockerfile"]),
}
NOTES_CWD = "C:\\Users\\alex\\notes"

CODE_USER = [
    "the build is failing again on {proj}, can you look",
    "add a test for the {stack} part, it keeps breaking",
    "why does the deploy fail after I updated {file}",
    "refactor {file} so the function is shorter",
    "fix the error when I run the app locally",
    "can you update the readme with the new setup steps",
    "the login page shows a blank screen after the update",
    "make the {stack} code faster, it takes 3 seconds",
    "write a script that cleans up old log files",
    "the tests pass locally but fail in CI",
    "add error handling around the database call",
    "rename the module and update every import",
    "how do I cache the response so the page loads quicker",
    "the server crashes when two users save at once",
    "check {file} for anything obviously wrong",
    "can we deploy this tonight or is it risky",
]
CODE_ASSIST = [
    "The build fails because a dependency changed its version; pinning it fixes the error.",
    "I updated {file} and added a small test so this does not break again.",
    "The function was doing three things at once, so I split it into smaller pieces.",
    "The deploy step reads the wrong config file; pointing it at the production config fixes it.",
    "This error comes from a missing environment variable when the app starts.",
    "I ran the tests and they pass now; the slow one was hitting the real database.",
    "Caching the response in memory for a minute removes most of the load.",
    "The crash happens because two requests write the same row; a lock around the save fixes it.",
    "I added error handling so a failed call shows a message instead of a blank page.",
    "The {stack} setup looks fine; the real problem is the order of the imports.",
    "Here is the change, and the app starts cleanly on my side now.",
    "The script deletes log files older than 30 days and prints what it removed.",
    "CI uses a different Python version, which is why the tests only fail there.",
    "I would wait with the deploy until the migration has been tested on a copy of the data.",
]
CODE_SNIPPETS = [
    "def load_config(path):\n    with open(path) as f:\n        return json.load(f)\n",
    "for item in items:\n    if not item.get('id'):\n        continue\n    save(item)\n",
    "const data = await fetch(url).then(r => r.json());\nsetRows(data.rows ?? []);\n",
    "fn main() {\n    let args = Cli::parse();\n    run(args).unwrap();\n}\n",
    "try:\n    result = client.get(url, timeout=10)\nexcept TimeoutError:\n    result = None\n",
    "val intent = Intent(this, MainActivity::class.java)\nstartActivity(intent)\n",
]
FILLER_ERRORS = [
    "ModuleNotFoundError: No module named 'requests'",
    "TypeError: Cannot read properties of undefined (reading 'map')",
    "KeyError: 'user_id'",
    "Error: connect ECONNREFUSED 127.0.0.1:5432",
    "warning: unused variable `count`",
    "FAILED tests/test_api.py::test_login - AssertionError",
]

STOCKS = ["INFY", "TCS", "TITAN", "NVDA", "TSLA", "ASIANPAINT", "MSFT", "AAPL"]
STOCK_USER = [
    "is {t} overvalued at this price",
    "summarise the last quarter results of {t}",
    "compare the margins of {t} with its peers",
    "what is a sensible stop loss for {t}",
    "should I add more {t} to my portfolio or wait",
    "explain the PE ratio of {t} in simple words",
    "what are the main risks for {t} this year",
]
STOCK_ASSIST = [
    "The stock trades at a higher multiple than its five year average, so a lot of growth is priced in.",
    "Revenue grew in the quarter, but margins fell because of higher costs.",
    "A stop loss of about 8 to 10 percent below your entry price is a common rule of thumb.",
    "Compared with peers the company has better cash flow but slower growth.",
    "The main risks are a slowdown in demand, currency moves and rising input costs.",
    "I cannot tell you what to buy, but you can split the purchase over a few months.",
    "The PE ratio is the price divided by earnings per share; a high one means investors expect growth.",
]
CITIES = ["Goa", "Lisbon", "Kyoto", "Hampi", "Ladakh", "Istanbul", "Bali", "Coorg", "Prague", "Jaipur"]
TRAVEL_USER = [
    "plan a 5 day trip to {c} in October",
    "which area should I stay in when I visit {c}",
    "is the train or the flight better to reach {c}",
    "what should I pack for {c} in winter",
    "make a day by day plan for {c} with some free time",
    "how much money should I keep for food in {c}",
    "find a cheap hotel near the old town in {c}",
]
TRAVEL_ASSIST = [
    "Day 1 is for arriving and walking around the old town; keep the evening free.",
    "Stay near the centre so you can walk to most places and save on taxis.",
    "The flight is faster, but the overnight train saves a hotel night.",
    "Pack layers, comfortable shoes and a light rain jacket.",
    "Budget about 1,500 a day for food if you eat at local places.",
    "Book the hotel early; prices go up close to the date.",
]
ROLES = ["product analyst", "data engineer", "business analyst", "frontend developer", "consultant", "operations associate"]
COVER_USER = [
    "write a cover letter for a {r} role",
    "make my cover letter shorter and less formal",
    "add a line about my internship to the cover letter",
    "is this cover letter too long for a {r} job",
    "rewrite the opening paragraph so it sounds confident",
]
COVER_ASSIST = [
    "Dear Hiring Team, I am writing to apply for the {r} role. In my last internship I built reports that the team used every week.",
    "I shortened it to three paragraphs and removed the repeated points.",
    "The opening now says what you did and what you want to do next.",
    "One page is enough; recruiters read the first lines most closely.",
    "I added your internship result with a number, which makes it stronger.",
]
DISHES = ["dal makhani", "pasta", "banana bread", "paneer tikka", "fried rice", "pancakes", "chicken curry", "omelette"]
RECIPE_USER = [
    "how do I make {d} for four people",
    "can I make {d} without an oven",
    "what can I use instead of cream in {d}",
    "{d} turned out too salty, how do I fix it",
    "make a shopping list for {d}",
]
RECIPE_ASSIST = [
    "Prep takes about 15 minutes and cooking about 30; taste and adjust the salt at the end.",
    "You can use a pan with a lid instead of the oven; keep the heat low.",
    "Milk with a spoon of butter works instead of cream.",
    "Add a little water or a boiled potato to take the extra salt away.",
    "You will need onions, tomatoes, oil, salt and the main ingredient.",
]
DEVICES = ["laptop", "router", "printer", "monitor", "phone", "keyboard", "speaker", "desktop PC"]
HW_USER = [
    "my {dv} keeps turning off by itself",
    "the {dv} is very slow since the last update",
    "the {dv} makes a loud noise when it starts",
    "how do I reset the {dv} to factory settings",
    "my {dv} does not connect to the wifi any more",
    "the battery of my {dv} drains in two hours",
]
HW_ASSIST = [
    "Try a full restart first, then check whether an update is waiting.",
    "Clean the vents; dust makes it overheat and shut down.",
    "Hold the reset button for ten seconds until the light blinks.",
    "Update the driver from the maker's site, not from a third party tool.",
    "If it still fails, the battery or the power supply may need to be replaced.",
    "Check the screen brightness and the apps running in the background.",
]
MONEY_USER = [
    "help me make a monthly budget",
    "how much should I save every month",
    "is a fixed deposit better than a mutual fund for one year",
    "how do I track my expenses without an app",
    "explain how credit card interest works",
]
MONEY_ASSIST = [
    "Split the money into needs, wants and savings, then adjust each month.",
    "Saving a fifth of your income is a good start if you have no loans.",
    "For one year a fixed deposit is safer; a fund can go down in the short run.",
    "A simple spreadsheet with one row per expense works well.",
    "Interest is charged only on the amount you do not pay by the due date.",
]
STUDY_USER = [
    "explain the difference between a process and a thread",
    "summarise this chapter on market structures",
    "make flashcards for the statistics exam",
    "what is the central limit theorem in simple words",
    "give me practice questions on probability",
    "explain supply and demand with an example",
]
STUDY_ASSIST = [
    "A process has its own memory; threads share the memory of their process.",
    "Here are ten flashcards with a question on one side and the answer on the other.",
    "The average of many samples looks like a normal curve, whatever the original shape.",
    "When the price goes up people buy less, and sellers want to sell more.",
    "Practice question 1: two dice are thrown, what is the chance the sum is 7?",
]
EMAIL_USER = [
    "write an email to my landlord about the leaking tap",
    "draft a polite reminder for an unpaid invoice",
    "reply to this email and say I can meet next week",
    "make this email sound more professional",
]
EMAIL_ASSIST = [
    "Subject: Leaking tap in the kitchen. Hello, the kitchen tap has been leaking since Monday.",
    "Subject: Friendly reminder. I hope you are well; this is a reminder about the payment due last week.",
    "Thanks for your email. Next week works for me; Tuesday or Wednesday afternoon would be best.",
    "I made the tone more formal and removed the extra sentences.",
]
HINGLISH_USER = [
    "yaar mujhe kal ke liye ek plan chahiye",
    "ye kaam abhi tak complete nahi hua, kya karu",
    "ghar pe internet slow chal raha hai",
    "mujhe thoda simple tarike se samjhao",
    "kal se gym jaana start karna hai",
    "office ke liye kya pehnu, kuch idea do",
]
HINGLISH_ASSIST = [
    "Theek hai, pehle ek list banao, phir ek ek kaam karo.",
    "Router ko restart karo aur dekho speed better hoti hai ya nahi.",
    "Simple shabdon mein: ek step pe focus karo, baaki baad mein.",
    "Shuru mein hafte mein teen din kaafi hai.",
]
DEVANAGARI = ["यह बहुत अच्छा है।", "कल मिलते हैं।", "मुझे यह समझ नहीं आया।", "धन्यवाद, यह काम कर गया।"]

TOPICS = ["code", "code", "code", "stock", "travel", "cover", "recipe", "hardware", "money", "study", "email", "hinglish"]
BANKS = {
    "stock": (STOCK_USER, STOCK_ASSIST), "travel": (TRAVEL_USER, TRAVEL_ASSIST), "cover": (COVER_USER, COVER_ASSIST),
    "recipe": (RECIPE_USER, RECIPE_ASSIST), "hardware": (HW_USER, HW_ASSIST), "money": (MONEY_USER, MONEY_ASSIST),
    "study": (STUDY_USER, STUDY_ASSIST), "email": (EMAIL_USER, EMAIL_ASSIST), "hinglish": (HINGLISH_USER, HINGLISH_ASSIST),
}
SAME_TITLES = ["Fix the build", "Fix the build", "Fix the build error", "Untitled", "Untitled", "New chat",
               "Quick question", "Help", "Debug", "Update tests"]
TOPIC_TITLES = {"stock": "{t} analysis", "travel": "{c} trip", "cover": "Cover letter {r}", "recipe": "{d} recipe",
                "hardware": "{dv} problem", "money": "Budget help", "study": "Study notes", "email": "Email draft",
                "hinglish": "", "code": "{proj}: {u}"}

# --------------------------------------------------------------------------- needle vocabulary
# Words that never appear in the filler text above. The builder checks this.

RARE = """
thermistor gasket solenoid flywheel sprocket carburetor alternator rheostat grommet bezel heatsink
gimbal ratchet spindle armature sundial lantern marigold tamarind saffron cardamom fenugreek jaggery
kohlrabi artichoke rutabaga persimmon kumquat lychee jackfruit durian quinoa barley sorghum millet
anchovy sardine mackerel halibut walrus pelican flamingo heron kingfisher woodpecker hornbill toucan
mongoose porcupine armadillo hedgehog lemur gibbon tapir okapi narwhal axolotl salamander chameleon
gecko iguana tortoise scorpion tarantula firefly glacier fjord archipelago estuary savanna tundra
mangrove lagoon canyon plateau volcano geyser monsoon blizzard tornado drizzle hailstone sleet
obelisk minaret pagoda ziggurat citadel rampart drawbridge portcullis gazebo pergola trellis
chandelier armoire ottoman credenza futon hammock bunkbed bookshelf wardrobe dresser
harmonica ukulele bassoon clarinet oboe tuba xylophone tambourine sitar tabla santoor sarangi
cribbage backgammon mahjong dominoes croquet badminton squash fencing archery curling bobsled
origami calligraphy pottery embroidery crochet knitting quilting woodturning glassblowing
sextant astrolabe barometer hygrometer anemometer seismograph periscope telescope microscope
paprika oregano rosemary thyme tarragon wasabi horseradish turmeric nutmeg cinnamon
pistachio cashew hazelnut walnut macadamia almond chestnut pecan
zeppelin catamaran schooner trawler hovercraft gondola rickshaw tramcar funicular monorail
kaleidoscope metronome pendulum hourglass compass abacus quill parchment papyrus
nebula quasar pulsar comet asteroid meteorite eclipse solstice equinox aurora
gargoyle trebuchet catapult halberd scimitar rapier gauntlet chainmail visor
lighthouse windmill aqueduct viaduct causeway breakwater jetty boardwalk promenade
tapestry mosaic fresco lithograph etching woodcut engraving silhouette diorama
saxophone accordion bagpipe banjo mandolin cello harpsichord didgeridoo marimba
cobbler blacksmith tinsmith wheelwright cooper glazier thatcher chandler saddler
avalanche landslide whirlpool riptide sandbar shoal atoll isthmus peninsula delta
caramel nougat marzipan praline meringue souffle custard truffle brioche croissant
falafel hummus tahini couscous paella risotto gnocchi ravioli lasagna tortellini
sequoia baobab eucalyptus magnolia hibiscus jasmine lavender peony orchid tulip
""".split()

STEMS = [  # (form in the chat, form typed)
    ("invoices", "invoice"), ("refunded", "refund"), ("throttling", "throttled"),
    ("subscriptions", "subscription"), ("reimbursed", "reimbursement"), ("calibrating", "calibration"),
    ("vaccinated", "vaccination"), ("geocoding", "geocoded"), ("paginated", "pagination"),
    ("debounced", "debouncing"), ("tokenizing", "tokenized"), ("amortized", "amortization"),
    ("depreciating", "depreciation"), ("hedging", "hedged"), ("rebalancing", "rebalanced"),
    ("itineraries", "itinerary"), ("layovers", "layover"), ("marinating", "marinated"), ("fermenting", "fermented"),
    ("kneaded", "kneading"), ("soldering", "soldered"), ("overheating", "overheated"), ("onboarding", "onboarded"),
    ("shortlisted", "shortlisting"), ("negotiating", "negotiation"), ("annotated", "annotations"),
    ("sharding", "sharded"), ("dehydrated", "dehydration"), ("composting", "composted"),
    ("watermarking", "watermarked"), ("bookmarking", "bookmarked"),
]
ID_WORDS = """parcel tariff quota voucher coupon ledger shipment courier warehouse pallet manifest
waybill consignment freight docket rebate surcharge levy stipend payroll roster shift badge turnstile
kiosk locker beacon sensor gauge valve nozzle hopper conveyor bracket""".split()
ID_VERBS = ["load", "fetch", "parse", "build", "sync", "resolve", "apply", "compute", "render", "validate"]
ERRORS = [  # (message in the chat, fragment typed)
    ("Error: listen EADDRINUSE: address already in use :::4173", "EADDRINUSE"),
    ("error[E0382]: borrow of moved value: `cfg`", "borrow of moved value"),
    ("Segmentation fault (core dumped)", "segmentation fault"),
    ("ssl.SSLCertVerificationError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed", "CERTIFICATE_VERIFY_FAILED"),
    ("RecursionError: maximum recursion depth exceeded while calling a Python object", "maximum recursion depth"),
    ("ERROR: deadlock detected while waiting for ShareLock", "deadlock detected"),
    ("ENOSPC: System limit for number of file watchers reached", "file watchers reached"),
    ("Container exited: OOMKilled (exit code 137)", "OOMKilled"),
    ("java.lang.NullPointerException: Attempt to invoke virtual method on a null object reference", "null object reference"),
    ("fatal: refusing to merge unrelated histories", "unrelated histories"),
    ("TS2589: Type instantiation is excessively deep and possibly infinite", "excessively deep"),
    ("panic: assignment to entry in nil map", "nil map"),
    ("OSError: [WinError 32] The process cannot access the file because it is being used by another process", "WinError 32"),
    ("django.db.utils.OperationalError: no such table: auth_group", "such table auth_group"),
    ("Unhandled Runtime Error: Hydration failed because the initial UI does not match", "hydration failed"),
    ("RuntimeError: CUDA error: device-side assert triggered", "device-side assert"),
    ("xcrun: error: invalid active developer path", "invalid active developer path"),
    ("Error: Cannot find module 'sharp'", "cannot find module sharp"),
    ("Execution failed for task ':app:mergeDebugResources'", "mergeDebugResources"),
    ("error: externally-managed-environment", "externally-managed-environment"),
    ("Exception in thread main java.lang.StackOverflowError", "StackOverflowError"),
    ("SQLSTATE[HY000] [2002] Connection refused", "SQLSTATE HY000"),
    ("ValueError: could not convert string to float: 'N/A'", "could not convert string to float"),
    ("watchdog: BUG: soft lockup - CPU#3 stuck for 22s", "soft lockup"),
    ("Stop code: DRIVER_IRQL_NOT_LESS_OR_EQUAL", "IRQL_NOT_LESS_OR_EQUAL"),
    ("npm ERR! code ELIFECYCLE", "ELIFECYCLE"),
    ("Mixed Content: the page was loaded over HTTPS but requested an insecure stylesheet", "mixed content insecure"),
    ("AttributeError: 'NoneType' object has no attribute 'group'", "NoneType attribute group"),
]
SYNONYMS = [  # (sentences put in the chat, two-word description typed). The typed words are mostly not in the chat.
    (["my scooter's clutch is slipping and the mechanic wants to replace the pressure plate"], "bike repair"),
    (["I want to quit my current job and give notice next month"], "resignation letter"),
    (["the puppy keeps chewing my shoes when I go out"], "dog training"),
    (["my landlord kept the security deposit after I moved out"], "rent dispute"),
    (["I want to run a half marathon in March, give me a weekly schedule"], "jogging routine"),
    (["the toddler wakes up at 3 am every night and will not go back to bed"], "baby sleep"),
    (["my tooth hurts when I drink something cold"], "dental pain"),
    (["I need a gift for my sister who just had her first child"], "present newborn"),
    (["the ceiling has a damp patch after the heavy rain"], "roof leak"),
    (["I keep forgetting to pay the electricity bill on time"], "utility dues"),
    (["help me get ready for the panel round at the consulting firm"], "interview prep"),
    (["the cat stopped eating since yesterday and sleeps all day"], "sick pet"),
    (["I want to learn to play guitar chords in a month"], "music lessons"),
    (["my grandmother needs a wheelchair that folds into a car boot"], "mobility aid"),
    (["we are moving to a new flat and need to pack the kitchen"], "house shifting"),
    (["my bank blocked the card after a payment abroad"], "card frozen"),
    (["the car battery died in the parking lot this morning"], "vehicle wont start"),
    (["I want to stop scrolling my phone late at night"], "screen addiction"),
    (["write a toast for my best friend's wedding reception"], "marriage speech"),
    (["my visa appointment got cancelled and I fly in two weeks"], "embassy reschedule"),
    (["I want to grow tomatoes on my balcony"], "terrace gardening"),
    (["my knee hurts after squats at the gym"], "joint injury"),
    (["the neighbours play loud music after midnight"], "noise complaint"),
    (["I lost my wallet on the bus with my id inside"], "missing documents"),
    (["make a schedule so my roommates share the cleaning"], "chore chart"),
    (["my laptop screen cracked when it fell off the table"], "display broken"),
]
HINGLISH_PAIRS = [  # (spelling in the chat, spelling typed)
    ("hisaab", "hisab"), ("dukaan", "dukan"), ("udhaar", "udhar"), ("kiraaya", "kiraya"), ("shaadi", "shadi"),
    ("mehendi", "mehndi"), ("naukri", "nokri"), ("padhaai", "padhai"), ("bimaari", "bimari"), ("dawaai", "dawai"),
    ("sabzi", "sabji"), ("rishtedaar", "rishtedar"), ("tyohaar", "tyohar"), ("karza", "karja"), ("mausam", "mosam"),
    ("imtihaan", "imtihan"), ("pataakhe", "patakhe"), ("chhutti", "chutti"), ("intezaam", "intezam"),
    ("jhagda", "jhagra"), ("zyaada", "jyada"), ("bahut", "bohot"), ("accha", "acha"), ("kharcha", "kharch"),
    ("paise", "pese"), ("baarish", "barish"), ("khaana", "khana"), ("doodh", "dudh"), ("dhanyavaad", "dhanyawad"),
    ("mithaai", "mithai"), ("gaadi", "gadi"), ("chaabi", "chabi"), ("paani", "pani"), ("raasta", "rasta"),
    ("kahaani", "kahani"), ("zaroor", "jaroor"), ("mehenga", "mehnga"), ("bazaar", "bazar"), ("aaraam", "aram"),
    ("ladki", "larki"), ("subah", "subha"), ("kapde", "kapre"), ("samajh", "samaj"), ("pehle", "pahle"),
    ("theek", "thik"), ("chaai", "chai"), ("nashta", "nashtaa"), ("thakaan", "thakan"),
]
OLD_COMMON = ["router", "webhook", "dashboard", "portfolio", "scraper", "spreadsheet", "printer", "playlist",
              "calendar", "chatbot", "newsletter", "backup", "timetable", "resume", "podcast", "extension",
              "widget", "budget", "tracker", "plugin", "workout", "invoice", "checklist", "website"]
COMMON = ["build", "error", "deploy", "test", "update", "function", "login", "server", "stock", "price",
          "hotel", "trip", "recipe", "battery", "letter", "budget", "file", "database", "screen", "money",
          "plan", "app", "code", "page"]

CLASSES = ["exact_rare", "common_plus_rare", "two_words", "misspelt", "stem", "identifier", "number", "error",
           "title_only", "assistant_only", "code_only", "synonym", "hinglish", "old_long"]

# --------------------------------------------------------------------------- chats


def _uid(key: str) -> str:
    return str(uuid.uuid5(NS, key))


class Chat:
    def __init__(self, key: str, src: str, when: datetime, topic: str, cwd: str = ""):
        self.key, self.src, self.when, self.topic, self.cwd = key, src, when, topic, cwd
        self.turns: List[dict] = []  # {"r": "u"|"a", "text", "code", "write": (path, content)|None, "att", "tool"}
        self.title: Optional[str] = None  # web name / code custom title; None = derived by the tool
        self.summary: Optional[str] = None
        self.needles = 0
        self.title_needle = False

    @property
    def index_id(self) -> str:
        if self.src == "web":
            return "web:" + _uid(self.key)
        return "cc:" + _uid(self.key)

    def all_text(self) -> str:
        bits = [self.title or "", self.summary or "", self.cwd]
        for t in self.turns:
            bits.append(t["text"])
            if t.get("code"):
                bits.append(t["code"])
            if t.get("write"):
                bits += list(t["write"])
            if t.get("tool"):
                bits.append(t["tool"])
            for n, x in t.get("att", []):
                bits += [n, x]
        return "\n".join(bits)


def _fill(tmpl: str, rng: random.Random, proj: str = "") -> str:
    p = PROJECTS.get(proj)
    return tmpl.format(
        proj=proj or "the app", stack=rng.choice(p[1]) if p else "backend", file=rng.choice(p[2]) if p else "main.py",
        t=rng.choice(STOCKS), c=rng.choice(CITIES), r=rng.choice(ROLES), d=rng.choice(DISHES), dv=rng.choice(DEVICES),
        u="")


def _turns(rng: random.Random, topic: str, n: int, proj: str, src: str) -> List[dict]:
    out = []
    for i in range(n):
        if i % 2 == 0:
            if topic == "code":
                text = _fill(rng.choice(CODE_USER), rng, proj)
            else:
                text = _fill(rng.choice(BANKS[topic][0]), rng, proj)
            if topic == "hinglish" and rng.random() < 0.3:
                text += " " + rng.choice(DEVANAGARI)
            out.append({"r": "u", "text": text, "att": []})
        else:
            if src == "hist":
                continue
            bank = CODE_ASSIST if topic == "code" else BANKS[topic][1]
            k = rng.randint(2, 5)
            text = " ".join(_fill(rng.choice(bank), rng, proj) for _ in range(k))
            t = {"r": "a", "text": text, "att": []}
            if topic == "code" and rng.random() < 0.35:
                t["code"] = rng.choice(CODE_SNIPPETS)
            if topic == "code" and src == "code" and rng.random() < 0.3:
                t["tool"] = "$ npm test\n" + rng.choice(FILLER_ERRORS)
            out.append(t)
    return out


def _make_chat(rng: random.Random, key: str, when: Optional[datetime] = None, n: Optional[int] = None,
               src: Optional[str] = None) -> Chat:
    topic = rng.choice(TOPICS)
    if src is None:
        r = rng.random()
        src = "code" if (topic == "code" and r < 0.8) or (topic != "code" and r < 0.15) else ("hist" if r < 0.25 else "web")
    if when is None:
        when = START + timedelta(seconds=rng.random() * (END - START).total_seconds())
    proj = rng.choice(list(PROJECTS)) if topic == "code" else ""
    cwd = ""
    if src in ("code", "hist"):
        cwd = PROJECTS[proj][0] if proj else NOTES_CWD
    if n is None:
        r = rng.random()
        n = rng.randint(5, 12) if r < 0.55 else rng.randint(13, 50) if r < 0.85 else rng.randint(51, 120) if r < 0.97 \
            else rng.randint(121, 200)
    c = Chat(key, src, when, topic, cwd)
    if n >= 30 and rng.random() < 0.4:  # the chat changes topic half way
        other = rng.choice([t for t in TOPICS if t != topic])
        c.turns = _turns(rng, topic, n // 2, proj, src) + _turns(rng, other, n - n // 2, proj, src)
    else:
        c.turns = _turns(rng, topic, n, proj, src)
    if src == "web":
        r = rng.random()
        if r < 0.45:
            c.title = rng.choice(SAME_TITLES)
        elif r < 0.85 and topic != "code":
            c.title = _fill(TOPIC_TITLES[topic], rng) or rng.choice(SAME_TITLES)
        else:
            c.title = ""  # the tool uses the first message
        if topic in ("cover", "study") and rng.random() < 0.3:
            c.turns[0]["att"] = [("resume.pdf" if topic == "cover" else "notes.pdf",
                                  "Experience: two internships. Skills: Excel, SQL, presentations.")]
    elif src == "code":
        r = rng.random()
        if r < 0.45:
            c.summary = rng.choice(SAME_TITLES)
        elif r < 0.6:
            c.title = rng.choice(SAME_TITLES)
    return c


# --------------------------------------------------------------------------- needles

USER_WRAP = ["also check the {w} part again", "I think the {w} is the real problem here",
             "what about {w}, does that matter", "remember the {w} thing from before", "can you explain {w} once more"]
ASSIST_WRAP = ["One more detail: {w} is what decides this.", "The note about {w} still applies here.",
               "That is mostly because of {w}.", "Keep {w} in mind for the next step."]


def _typo(rng: random.Random, w: str) -> str:
    for _ in range(50):
        kind = rng.choice(["drop", "swap", "vowel", "double"])
        i = rng.randint(1, len(w) - 2)
        if kind == "drop":
            t = w[:i] + w[i + 1:]
        elif kind == "swap":
            t = w[:i] + w[i + 1] + w[i] + w[i + 2:]
        elif kind == "vowel":
            vs = [j for j in range(1, len(w)) if w[j] in "aeiou"]
            if not vs:
                continue
            j = rng.choice(vs)
            t = w[:j] + rng.choice([v for v in "aeiou" if v != w[j]]) + w[j + 1:]
        else:
            t = w[:i] + w[i] + w[i:]
        if t != w:
            if len(w) >= 9 and rng.random() < 0.4:  # a second slip in long words
                j = rng.randint(1, len(t) - 2)
                t2 = t[:j] + t[j + 1:]
                if t2 != w:
                    t = t2
            return t
    return w[:-1]


class Builder:
    def __init__(self, core: int, per_class: int, seed: int):
        self.rng = random.Random(seed)
        self.per_class = per_class
        self.chats: List[Chat] = []
        self.queries: List[dict] = []
        self.rare = list(RARE)
        self.rng.shuffle(self.rare)
        n_old = per_class
        crng = random.Random(seed + 1)
        for i in range(core - n_old):
            self.chats.append(_make_chat(crng, f"K{i:04d}"))
        self.old_hosts = []
        for j in range(n_old):  # old, long chats (Jan to Apr 2025, 150 to 200 messages)
            when = datetime(2025, 1, 6) + timedelta(days=crng.randint(0, 110), minutes=crng.randint(0, 900))
            c = _make_chat(crng, f"K{core - n_old + j:04d}", when=when, n=crng.randint(150, 200),
                           src=crng.choice(["code", "web"]))
            self.chats.append(c)
            self.old_hosts.append(c)
        self.text_cache: Dict[str, str] = {}

    # ---- helpers
    def take_rare(self) -> str:
        return self.rare.pop()

    def pick(self, ok, avoid=()) -> Chat:
        cands = [c for c in self.chats if c not in self.old_hosts and c not in avoid and c.needles < 3 and ok(c)]
        c = self.rng.choice(cands)
        c.needles += 1
        return c

    def put(self, c: Chat, role: str, sentence: str, where: str = "any", field: str = "text") -> int:
        """Add a sentence to one of the chat's turns of that role. where: any | early | late | deep."""
        idx = [i for i, t in enumerate(c.turns) if t["r"] == role]
        if not idx:
            c.turns.append({"r": role, "text": sentence, "att": []})
            return len(c.turns) - 1
        n = len(idx)
        if where == "early":
            pool = idx[:max(1, n // 3)]
        elif where == "late":
            pool = idx[n // 2:] or idx
        elif where == "deep":
            pool = idx[max(1, int(n * 0.6)):] or idx
        else:
            pool = idx
        i = self.rng.choice(pool)
        t = c.turns[i]
        if field == "text":
            t["text"] = (t["text"] + " " + sentence) if self.rng.random() < 0.5 else (sentence + " " + t["text"])
        else:
            t[field] = (t.get(field) or "") + sentence
        return i

    def put_user(self, c: Chat, w: str, where: str = "any") -> None:
        self.put(c, "u", self.rng.choice(USER_WRAP).format(w=w), where)

    def put_any(self, c: Chat, w: str, where: str = "any") -> None:
        if c.src == "hist" or self.rng.random() < 0.5:
            self.put_user(c, w, where)
        else:
            self.put(c, "a", self.rng.choice(ASSIST_WRAP).format(w=w), where)

    def q(self, cls: str, query: str, target: Chat, words: List[str], decoys=(), check: str = "words") -> None:
        self.queries.append({"id": f"{cls}-{len([x for x in self.queries if x['class'] == cls]):02d}", "class": cls,
                             "q": query, "target": target.key, "words": words, "decoys": [d.key for d in decoys],
                             "check": check})

    # ---- one method per class
    def build_needles(self) -> None:
        rng, k = self.rng, self.per_class
        for _ in range(k):  # one exact rare word, once, anywhere (often deep)
            w = self.take_rare()
            c = self.pick(lambda c: True)
            if c.src == "web" and rng.random() < 0.15:
                c.turns[0]["att"] = c.turns[0].get("att", []) + [("brief.pdf", "Scope and notes. " + w.capitalize() + " supplier list.")]
            else:
                self.put_any(c, w, rng.choice(["any", "deep"]))
            self.q("exact_rare", w, c, [w])
        for i in range(k):  # a common word plus a rare one; the rare one also in 3 other chats
            cw, w = COMMON[i % len(COMMON)], self.take_rare()
            c = self.pick(lambda c: True)
            if rng.random() < 0.5:
                self.put(c, "u", f"the {cw} broke again after the {w} change", rng.choice(["any", "deep"]))
            else:
                self.put_user(c, w, "deep")
                self.put(c, "u", f"and the {cw} too", "early")
            decoys = [self.pick(lambda d, cw=cw: cw not in self.text(d).lower(), avoid=[c]) for _ in range(3)]
            for d in decoys:
                self.put_any(d, w)
            self.q("common_plus_rare", f"{cw} {w}", c, [cw, w], decoys)
        for _ in range(k):  # two words from different turns (often across a topic change)
            a, b = self.take_rare(), self.take_rare()
            c = self.pick(lambda c: len(c.turns) >= 8)
            self.put_any(c, a, "early")
            self.put_any(c, b, "late")
            decoys = [self.pick(lambda d: True, avoid=[c]) for _ in range(4)]
            for d in decoys[:2]:
                self.put_any(d, a)
            for d in decoys[2:]:
                self.put_any(d, b)
            self.q("two_words", f"{a} {b}", c, [a, b], decoys)
        for _ in range(k):  # a misspelt word
            w = self.take_rare()
            while len(w) < 6:
                w = self.take_rare()
            c = self.pick(lambda c: True)
            self.put_any(c, w)
            self.q("misspelt", _typo(rng, w), c, [w], check="typo")
        stems = list(STEMS)
        rng.shuffle(stems)
        for i in range(k):  # another form of the word (plural, -ing, -ed, -tion)
            have, typed = stems[i % len(stems)]
            c = self.pick(lambda c: True)
            self.put_any(c, have)
            self.q("stem", typed, c, [have], check="typo")
        idw = list(ID_WORDS)
        rng.shuffle(idw)
        for i in range(k):  # part of an identifier or file name
            w1, w2 = idw[(2 * i) % len(idw)], idw[(2 * i + 1) % len(idw)]
            v = rng.choice(ID_VERBS)
            style = i % 5
            if style == 0:
                ident, typed = f"{v}_{w1}_{w2}", f"{w1}_{w2}"
            elif style == 1:
                ident, typed = f"{v}{w1.capitalize()}{w2.capitalize()}", f"{w1.capitalize()}{w2.capitalize()}"
            elif style == 2:
                ident, typed = f"{w1}-{w2}-worker", f"{w1}-{w2}"
            elif style == 3:
                ident, typed = f"app.{w1}.{w2}_timeout", f"{w1}.{w2}_timeout"
            else:
                ident, typed = f"{w1}_{w2}_report.py", f"{w1}_{w2}_report"
            c = self.pick(lambda c: c.src in ("code", "web"))
            if style == 4:
                self.put(c, "a", f"I saved the summary as {ident} in the output folder.", "any")
            else:
                line = f"result = {ident}(rows)\n" if style in (0, 1) else f"# setting: {ident} = 30\n"
                self.put(c, "a", "```\n" + line + "```", "any")
            self.q("identifier", typed, c, [ident.lower()], check="ident")
        used_nums = set()
        for i in range(k):  # a number or a version
            while True:
                style = i % 4
                if style == 0:
                    num = f"{rng.randint(2, 9)}.{rng.randint(10, 40)}.{rng.randint(0, 20)}"
                    sent = f"it only broke after upgrading to {num}"
                elif style == 1:
                    num = str(rng.randint(5100, 9900))
                    sent = f"the service runs on port {num} now"
                elif style == 2:
                    num = "0x" + "".join(rng.choice("0123456789abcdef") for _ in range(8))
                    sent = f"the installer stopped with code {num}"
                else:
                    num = f"{rng.randint(11, 99)},{rng.randint(100, 999)}"
                    sent = f"the final quote came to Rs {num} after tax"
                if num not in used_nums:
                    used_nums.add(num)
                    break
            c = self.pick(lambda c: True)
            self.put(c, "u", sent, "any")
            self.q("number", num, c, [num], check="phrase")
        errs = list(ERRORS)
        rng.shuffle(errs)
        for i in range(k):  # a fragment of an error message
            msg, typed = errs[i % len(errs)]
            c = self.pick(lambda c: c.src in ("code", "web", "hist"))
            if c.src == "code" and rng.random() < 0.6:
                self.put(c, "a", "\n$ run\n" + msg, "any", field="tool")
            else:
                self.put(c, "u", "getting this: " + msg, "any")
            self.q("error", typed, c, [msg.lower()], check="phrase")
        for _ in range(k):  # a word only in the title
            w = self.take_rare()
            c = self.pick(lambda c: c.src in ("web", "code") and not c.title_needle)
            c.title_needle = True
            c.title = rng.choice(["{W} notes", "Fix the {w} build", "{W}", "Question about {w}", "{W} plan"]).format(
                w=w, W=w.capitalize())
            self.q("title_only", w, c, [w])
        for _ in range(k):  # a word only in a long answer from Claude
            w = self.take_rare()
            c = self.pick(lambda c: c.src in ("web", "code"))
            filler = " ".join(rng.choice(ASSIST_LONG) for _ in range(rng.randint(12, 30)))
            cut = rng.randint(len(filler) // 3, len(filler))
            cut = filler.rfind(". ", 0, cut) + 2 if filler.rfind(". ", 0, cut) > 0 else 0
            self.put(c, "a", filler[:cut] + f"The {w} option is the one to watch. " + filler[cut:], "deep")
            self.q("assistant_only", w, c, [w])
        for i in range(k):  # a word only inside code
            w = self.take_rare()
            c = self.pick(lambda c: c.src in ("web", "code"))
            style = i % 4
            if style == 3 and c.src == "code":  # a big file Claude wrote, the word near its end
                body = "".join(f"def step_{j}(x):\n    return x + {j}\n\n" for j in range(260))
                body += f"def {w}_total(rows):\n    return sum(rows)\n"
                path = c.cwd + ("\\" if "\\" in c.cwd else "/") + "pipeline.py"
                i_turn = self.put(c, "a", "I wrote the pipeline module.", "any")
                c.turns[i_turn]["write"] = (path, body)
            else:
                code = [f"{w} = load_rows()\n", f"cfg['{w}'] = True\n", f"# {w} keeps the order stable\nrows.sort()\n",
                        f"total = {w}_count + 1\n"][style]
                self.put(c, "a", "```python\n" + code + "```", "any")
            self.q("code_only", w, c, [w])
        syn = list(SYNONYMS)
        rng.shuffle(syn)
        for i in range(k):  # a two-word description in other words
            sents, typed = syn[i % len(syn)]
            c = self.pick(lambda c: True)
            for s in sents:
                self.put(c, "u", s, "any")
            self.q("synonym", typed, c, [], check="synonym")
        pairs = list(HINGLISH_PAIRS)
        rng.shuffle(pairs)
        for i in range(k):  # Hinglish spelled another way
            (h1, t1), (h2, t2) = pairs[(2 * i) % len(pairs)], pairs[(2 * i + 1) % len(pairs)]
            c = self.pick(lambda c: True)
            self.put(c, "u", f"{h1} ka {h2} abhi tak clear nahi hua", "any")
            typed = f"{t1} {t2}" if i % 3 else t1
            self.q("hinglish", typed, c, [h1, h2] if i % 3 else [h1], check="typo")
        recent_short = [c for c in self.chats if c.when >= datetime(2026, 8, 1) and len(c.turns) <= 12
                        and c not in self.old_hosts]
        for i in range(k):  # the old long chat, while many recent short chats share a word
            cw, w = OLD_COMMON[i % len(OLD_COMMON)], self.take_rare()
            c = self.old_hosts[i]
            self.put(c, "u", f"the {cw} still shows the {w} warning", "deep")
            decoys = rng.sample(recent_short, min(6, len(recent_short)))
            for d in decoys:
                self.put(d, "u", f"quick {cw} question", "early")
                if d.src in ("web", "code") and not d.title_needle and rng.random() < 0.5:
                    d.title = f"{cw.capitalize()} help"
            self.q("old_long", f"{cw} {w}", c, [cw, w], decoys)

    def text(self, c: Chat) -> str:
        return c.all_text()


ASSIST_LONG = [
    "Start with the simplest version and measure it before changing anything.",
    "The first option is cheaper, but the second one is easier to change later.",
    "If the numbers look odd, check the units before anything else.",
    "Most of the time goes into the setup, so do that once and reuse it.",
    "Write down what you expect to happen, then compare it with what happened.",
    "There is no single right answer here; it depends on how often you will use it.",
    "Keep a copy of the old version until the new one has run for a week.",
    "A short list of steps is easier to follow than one long paragraph.",
]

# --------------------------------------------------------------------------- checks

_TOK = re.compile(r"[0-9a-z]+")


def _toks(s: str) -> set:
    return set(_TOK.findall(s.lower()))


def _TOK_TEXT(c: "Chat") -> str:
    return " ".join(_TOK.findall(c.all_text().lower()))


def verify(chats: List[Chat], queries: List[dict]) -> List[str]:
    """Problems with queries whose answer is not unique (another chat holds all its words)."""
    by_key = {c.key: c for c in chats}
    texts = {c.key: c.all_text().lower() for c in chats}
    toks = {k: _toks(v) for k, v in texts.items()}
    problems = []
    stem_sets = None
    for q in queries:
        tgt = q["target"]
        if q["check"] in ("words", "typo"):
            for w in q["words"]:
                if w not in toks[tgt]:
                    problems.append(f"{q['id']}: {w!r} missing from its target")
            need = [w for w in q["words"]]
            if q["check"] == "typo":
                need = list(_toks(q["q"]))  # the typed form must not be the answer of another chat
            others = [k for k, t in toks.items() if k != tgt and all(w in t for w in need)]
            if q["check"] == "words":
                allowed = set(q["decoys"])
                holders = [k for k, t in toks.items() if k != tgt and any(w in t for w in q["words"][-1:])]
                if q["class"] in ("exact_rare", "misspelt", "title_only", "assistant_only", "code_only"):
                    holders = [k for k, t in toks.items() if k != tgt and q["words"][0] in t]
                    if holders:
                        problems.append(f"{q['id']}: {q['words'][0]!r} also in {holders[:3]}")
                others = [k for k in others if True]
                _ = allowed
            if others:
                problems.append(f"{q['id']}: {q['q']!r} also fully in {others[:3]}")
        elif q["check"] in ("phrase", "ident"):
            w = q["words"][0]
            if w not in texts[tgt]:
                problems.append(f"{q['id']}: {w!r} missing from its target")
            others = [k for k, t in texts.items() if k != tgt and w in t]
            if others:
                problems.append(f"{q['id']}: {w!r} also in {others[:3]}")
        if q["class"] == "stem":  # the typed form's stem must lead only to the target
            from chatsearch import lexicon
            st = lexicon.stems(q["q"])[0]
            if stem_sets is None:
                stem_sets = {c.key: set(lexicon.stems(_TOK_TEXT(c))) for c in chats}
            others = [k for k, t in stem_sets.items() if k != tgt and st in t]
            if others:
                problems.append(f"{q['id']}: stem {st!r} also in {others[:3]}")
        if q["check"] == "synonym":
            need = _toks(q["q"])
            others = [k for k, t in toks.items() if k != tgt and need <= t]
            if others:
                problems.append(f"{q['id']}: {q['q']!r} also fully in {others[:3]}")
        if q["class"] == "title_only":
            c = by_key[tgt]
            body = "\n".join(t["text"] + (t.get("code") or "") for t in c.turns).lower()
            if q["words"][0] in _toks(body):
                problems.append(f"{q['id']}: title word also in the body")
    return problems


# --------------------------------------------------------------------------- writing the files

def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _spec_turns(c: Chat) -> List[dict]:
    out = []
    for t in c.turns:
        text = t["text"]
        if t["r"] == "u":
            out.append(U(text, att=t.get("att") or None))
            continue
        if t.get("code"):
            text += "\n\n```\n" + t["code"] + "```"
        tools = []
        if c.src == "code":
            if t.get("write"):
                tools.append(W(*t["write"]))
            if t.get("tool"):
                tools.append(B("npm run dev", t["tool"]))
        elif t.get("tool"):
            text += "\n" + t["tool"]
        elif t.get("write"):
            text += "\n```\n" + t["write"][1] + "```"
        out.append(A(text, tools))
    return out


def write(root: Path, chats: List[Chat]) -> Path:
    home = Path(root) / "home"
    projects_root = home / ".claude" / "projects"
    projects_root.mkdir(parents=True, exist_ok=True)
    downloads = home / "Downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    convs, hist = [], []
    for c in chats:
        when = c.when.strftime("%Y-%m-%d %H:%M")
        if c.src == "code":
            spec = {"key": c.key, "cwd": c.cwd, "when": when, "turns": _spec_turns(c), "branch": "main",
                    "summary": c.summary, "custom_title": c.title or None}
            _write_code_with_id(spec, projects_root, _uid(c.key))
        elif c.src == "web":
            spec = {"key": c.key, "when": when, "turns": _spec_turns(c), "name": c.title or ""}
            conv = _web_conv(spec)
            conv["uuid"] = _uid(c.key)
            convs.append(conv)
        else:  # prompts only, from history.jsonl (the transcript was deleted)
            t = c.when
            for turn in c.turns:
                if turn["r"] != "u":
                    continue
                t += timedelta(seconds=90)
                hist.append({"display": turn["text"], "pastedContents": {}, "timestamp": int(t.timestamp() * 1000),
                             "project": c.cwd, "sessionId": _uid(c.key)})
    hist.sort(key=lambda h: h["timestamp"])
    (home / ".claude" / "history.jsonl").write_text("\n".join(json.dumps(h, ensure_ascii=False) for h in hist) + "\n",
                                                    encoding="utf-8")
    projects = [{"uuid": _uid("project:" + n), "name": n, "description": "Notes for " + n, "is_private": True,
                 "created_at": _ts(START), "updated_at": _ts(START),
                 "docs": [{"uuid": _uid("doc:" + n), "filename": n.lower().replace(" ", "_") + ".md",
                           "content": "Background notes and links for " + n + ".", "created_at": _ts(START)}]}
                for n in ("Job search", "Stock journal", "Trips")]
    with zipfile.ZipFile(downloads / EXPORT_NAME, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("conversations.json", json.dumps(convs, ensure_ascii=False))
        zf.writestr("projects.json", json.dumps(projects, ensure_ascii=False))
        zf.writestr("users.json", json.dumps([{"uuid": "acc-0001", "full_name": "Test User"}]))
    return home


def _write_code_with_id(spec: dict, projects_root: Path, sid: str) -> None:
    """corpus._write_code names the session uuid5(corpus.NS, key); rename the file to our id."""
    old = _write_code(spec, projects_root)[3:]
    folder = projects_root / "".join(ch if ch.isalnum() else "-" for ch in spec["cwd"])
    src = folder / f"{old}.jsonl"
    text = src.read_text(encoding="utf-8").replace(old, sid)
    src.unlink()
    (folder / f"{sid}.jsonl").write_text(text, encoding="utf-8")


def build(root: Path, core: int = 400, extra: int = 0, per_class: int = 24, seed: int = SEED) -> dict:
    b = Builder(core, per_class, seed)
    b.build_needles()
    chats = list(b.chats)
    xrng = random.Random(seed + 7)
    for i in range(extra):
        chats.append(_make_chat(xrng, f"X{i:05d}"))
    problems = verify(chats, b.queries)
    bad = {p.split(":")[0] for p in problems}
    queries = [q for q in b.queries if q["id"] not in bad]
    for cls in CLASSES:  # a few dropped by chance is fine; many means the generator is broken
        n = sum(1 for q in queries if q["class"] == cls)
        if n < per_class * 0.85:
            raise ValueError(f"corpus check failed for {cls}:\n" + "\n".join(problems[:40]))
    b.queries = queries
    home = write(root, chats)
    ids = {c.key: c.index_id for c in chats}
    for q in b.queries:
        q["target_id"] = ids[q["target"]]
    n_msgs = sum(len(c.turns) for c in chats)
    return {"home": home, "ids": ids, "queries": b.queries, "dropped": sorted(bad), "chats": len(chats), "turns": n_msgs,
            "by_src": {s: sum(1 for c in chats if c.src == s) for s in ("code", "web", "hist")}}


if __name__ == "__main__":
    import sys
    import tempfile

    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp())
    info = build(out)
    print(f"{info['chats']} chats {info['by_src']}, {info['turns']} turns, {len(info['queries'])} queries -> {info['home']}")
