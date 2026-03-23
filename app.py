from colorsys import hls_to_rgb, rgb_to_hls
import hashlib
import html
import json
import os
import random
import sqlite3
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "pokemon_comments.db"

VERIFY_TOKEN = os.environ.get("IG_VERIFY_TOKEN", "handshake-dev-token")
TARGET_MEDIA_ID = os.environ.get("IG_TARGET_MEDIA_ID", "demo-post")
APP_BASE_URL = os.environ.get("APP_BASE_URL", "http://localhost:8000")
JOBS_FEED_URL = os.environ.get(
    "JOBS_FEED_URL",
    "https://joinhandshake.com/api/handshake-public-jobs.xml",
)
PORT = int(os.environ.get("PORT", "8000"))

JOBS_CACHE = {"fetched_at": 0.0, "jobs": [], "error": None}
JOBS_CACHE_TTL_SECONDS = 900

POKEMON_COUNT = 1025

THEME_RULES = [
    {
        "theme": "nursing",
        "keywords": [
            "nursing",
            "nurse",
            "healthcare",
            "public health",
            "pre-med",
            "biology",
            "medical",
            "clinic",
            "patient",
        ],
        "hat": "cross",
        "prop": "clipboard",
        "accent": "#6fd3c4",
        "label": "Healing Shift",
        "outfit": "scrubs",
    },
    {
        "theme": "business",
        "keywords": [
            "business",
            "finance",
            "accounting",
            "consulting",
            "economics",
            "sales",
            "marketing",
            "operations",
            "mba",
        ],
        "hat": "tie",
        "prop": "briefcase",
        "accent": "#7f95d1",
        "label": "Boardroom Mode",
        "outfit": "tailored suit",
    },
    {
        "theme": "engineering",
        "keywords": [
            "engineering",
            "computer science",
            "software",
            "developer",
            "data",
            "cyber",
            "it",
            "product",
            "ai",
            "analytics",
        ],
        "hat": "visor",
        "prop": "laptop",
        "accent": "#5bc0eb",
        "label": "Build Team",
        "outfit": "utility jacket",
    },
    {
        "theme": "education",
        "keywords": [
            "education",
            "teaching",
            "teacher",
            "history",
            "english",
            "literature",
            "writing",
            "communication",
        ],
        "hat": "cap",
        "prop": "book",
        "accent": "#f2c14e",
        "label": "Lesson Crew",
        "outfit": "cardigan",
    },
    {
        "theme": "creative",
        "keywords": [
            "design",
            "art",
            "media",
            "film",
            "graphic",
            "fashion",
            "music",
            "creative",
            "brand",
        ],
        "hat": "beret",
        "prop": "tablet",
        "accent": "#f28f3b",
        "label": "Studio Shift",
        "outfit": "statement jacket",
    },
    {
        "theme": "science",
        "keywords": [
            "chemistry",
            "physics",
            "research",
            "lab",
            "biotech",
            "science",
            "environmental",
            "geology",
        ],
        "hat": "goggles",
        "prop": "flask",
        "accent": "#70c1b3",
        "label": "Lab Team",
        "outfit": "field coat",
    },
]


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pokemon_workers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                comment_id TEXT NOT NULL UNIQUE,
                media_id TEXT NOT NULL,
                major_text TEXT NOT NULL,
                matched_job_title TEXT NOT NULL,
                matched_job_company TEXT NOT NULL,
                matched_job_summary TEXT NOT NULL,
                matched_job_url TEXT NOT NULL DEFAULT '',
                pokemon_name TEXT NOT NULL,
                pokemon_dex INTEGER NOT NULL DEFAULT 25,
                outfit_theme TEXT NOT NULL,
                outfit_label TEXT NOT NULL,
                outfit_prop TEXT NOT NULL,
                accent_color TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        try:
            conn.execute(
                "ALTER TABLE pokemon_workers ADD COLUMN pokemon_dex INTEGER NOT NULL DEFAULT 25"
            )
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute(
                "ALTER TABLE pokemon_workers ADD COLUMN matched_job_url TEXT NOT NULL DEFAULT ''"
            )
        except sqlite3.OperationalError:
            pass


def assign_pokemon(username: str, comment_id: str):
    seed = f"{username.lower()}:{comment_id}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    dex_number = (int(digest[:8], 16) % POKEMON_COUNT) + 1
    return dex_number, f"Pokemon #{dex_number:04d}"


def flatten_record(element):
    record = {}
    for child in list(element):
        key = child.tag.lower().split("}")[-1]
        text = " ".join(part.strip() for part in child.itertext() if part.strip())
        if not text:
            continue
        record.setdefault(key, []).append(text)
    return record


def candidate_records(root):
    children = list(root)
    if not children:
        return []

    repeated_tags = {}
    for child in children:
        tag = child.tag.lower().split("}")[-1]
        repeated_tags[tag] = repeated_tags.get(tag, 0) + 1

    repeated = {tag for tag, count in repeated_tags.items() if count > 1}
    if repeated:
        return [child for child in children if child.tag.lower().split("}")[-1] in repeated]
    return children


def canonical_job(record):
    all_text = []
    for values in record.values():
        all_text.extend(values)
    joined = " | ".join(all_text)

    title = first_present(
        record,
        [
            "title",
            "job_title",
            "position",
            "name",
            "role",
        ],
        fallback="Handshake Role",
    )
    company = first_present(
        record,
        [
            "company",
            "company_name",
            "employer_name",
            "organization",
            "brand",
        ],
        fallback="Handshake",
    )
    major_blob = first_present(
        record,
        [
            "major",
            "majors",
            "preferred_major",
            "preferred_majors",
            "college_major",
            "college_majors",
            "category",
            "categories",
            "job_function",
            "job_functions",
            "disciplines",
        ],
        fallback=joined,
    )
    summary = first_present(
        record,
        [
            "description",
            "summary",
            "job_description",
            "responsibilities",
        ],
        fallback=joined,
    )
    url = first_present(
        record,
        [
            "url",
            "apply_url",
            "job_url",
            "link",
            "absolute_url",
            "external_url",
            "posting_url",
            "landing_page",
            "job_link",
            "apply_link",
        ],
        fallback="",
    )
    searchable = " ".join([title, company, major_blob, summary, joined]).lower()

    return {
        "title": title,
        "company": company,
        "major_blob": major_blob,
        "summary": summary,
        "url": url,
        "searchable": searchable,
    }


def first_present(record, keys, fallback=""):
    for key in keys:
        values = record.get(key)
        if values:
            return values[0]
    return fallback


def fetch_jobs(force=False):
    now = time.time()
    if (
        not force
        and JOBS_CACHE["jobs"]
        and now - JOBS_CACHE["fetched_at"] < JOBS_CACHE_TTL_SECONDS
    ):
        return JOBS_CACHE["jobs"], JOBS_CACHE["error"]

    try:
        with urllib.request.urlopen(JOBS_FEED_URL, timeout=12) as response:
            xml_bytes = response.read()
        root = ET.fromstring(xml_bytes)
        jobs = []
        for item in candidate_records(root):
            record = flatten_record(item)
            if not record:
                continue
            jobs.append(canonical_job(record))
        JOBS_CACHE["jobs"] = jobs
        JOBS_CACHE["error"] = None if jobs else "Feed parsed but no job records were found."
        JOBS_CACHE["fetched_at"] = now
    except (urllib.error.URLError, ET.ParseError, TimeoutError, ValueError) as exc:
        JOBS_CACHE["error"] = str(exc)
        JOBS_CACHE["fetched_at"] = now
        if not JOBS_CACHE["jobs"]:
            JOBS_CACHE["jobs"] = sample_jobs()

    return JOBS_CACHE["jobs"], JOBS_CACHE["error"]


def sample_jobs():
    return [
        {
            "title": "Registered Nurse Resident",
            "company": "Starlight Health",
            "major_blob": "Nursing Public Health Biology",
            "summary": "Support patients, chart care plans, and work with the hospital team.",
            "url": "",
            "searchable": "registered nurse resident starlight health nursing public health biology support patients chart care plans hospital team",
        },
        {
            "title": "Business Operations Analyst",
            "company": "Northstar Advisory",
            "major_blob": "Business Finance Economics Accounting",
            "summary": "Build reports, partner with operations, and present findings to leadership.",
            "url": "",
            "searchable": "business operations analyst northstar advisory business finance economics accounting build reports partner operations leadership",
        },
        {
            "title": "Software Engineer, New Grad",
            "company": "Brightline Labs",
            "major_blob": "Computer Science Engineering Data Analytics",
            "summary": "Ship product features, write tests, and collaborate across product and design.",
            "url": "",
            "searchable": "software engineer new grad brightline labs computer science engineering data analytics ship product features write tests",
        },
        {
            "title": "Marketing Design Associate",
            "company": "Canvas Social",
            "major_blob": "Design Art Media Marketing Communications",
            "summary": "Create campaigns, shape brand visuals, and support growth launches.",
            "url": "",
            "searchable": "marketing design associate canvas social design art media marketing communications create campaigns brand visuals growth launches",
        },
        {
            "title": "Research Lab Assistant",
            "company": "Blue Peak Bio",
            "major_blob": "Chemistry Biology Research Environmental Science",
            "summary": "Run experiments, maintain lab notes, and prepare samples.",
            "url": "",
            "searchable": "research lab assistant blue peak bio chemistry biology research environmental science run experiments maintain lab notes prepare samples",
        },
    ]


def best_job_for_major(major_text):
    jobs, error = fetch_jobs()
    normalized = major_text.strip().lower()
    if not normalized:
        normalized = "general"

    tokens = [token for token in normalized.replace("/", " ").replace(",", " ").split() if token]
    best = None
    best_score = -1

    for job in jobs:
        score = 0
        searchable = job["searchable"]
        if normalized in searchable:
            score += 8
        for token in tokens:
            if token in searchable:
                score += 2
        if any(keyword in searchable for keyword in theme_keywords()):
            score += 1
        if score > best_score:
            best = job
            best_score = score

    if best is None:
        sample = sample_jobs()
        best = sample[0]
    return best, error


def theme_keywords():
    words = []
    for rule in THEME_RULES:
        words.extend(rule["keywords"])
    return words


def theme_for_major_and_job(major_text, job):
    haystack = f"{major_text} {job['title']} {job['major_blob']} {job['summary']}".lower()
    for rule in THEME_RULES:
        if any(keyword in haystack for keyword in rule["keywords"]):
            return rule
    return {
        "theme": "career",
        "hat": "badge",
        "prop": "portfolio",
        "accent": "#8d99ae",
        "label": "Career Mode",
        "outfit": "office fit",
    }


def create_worker(username, comment_id, media_id, major_text):
    with get_db() as conn:
        existing = conn.execute(
            "SELECT * FROM pokemon_workers WHERE comment_id = ?",
            (comment_id,),
        ).fetchone()
        if existing:
            return dict(existing), False, None

        matched_job, feed_error = best_job_for_major(major_text)
        theme = theme_for_major_and_job(major_text, matched_job)
        pokemon_dex, pokemon_name = assign_pokemon(username, comment_id)

        conn.execute(
            """
            INSERT INTO pokemon_workers (
                username,
                comment_id,
                media_id,
                major_text,
                matched_job_title,
                matched_job_company,
                matched_job_summary,
                matched_job_url,
                pokemon_name,
                pokemon_dex,
                outfit_theme,
                outfit_label,
                outfit_prop,
                accent_color
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                username,
                comment_id,
                media_id,
                major_text,
                matched_job["title"],
                matched_job["company"],
                matched_job["summary"],
                matched_job.get("url", ""),
                pokemon_name,
                pokemon_dex,
                theme["outfit"],
                theme["label"],
                theme["prop"],
                theme["accent"],
            ),
        )
        created = conn.execute(
            "SELECT * FROM pokemon_workers WHERE comment_id = ?",
            (comment_id,),
        ).fetchone()
        return dict(created), True, feed_error


def list_workers():
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM pokemon_workers
            ORDER BY created_at DESC, id DESC
            """
        ).fetchall()
    return [dict(row) for row in rows]


def setup_status():
    jobs, error = fetch_jobs()
    return {
        "feed_url": JOBS_FEED_URL,
        "feed_ok": bool(jobs),
        "feed_error": error,
        "job_count": len(jobs),
        "target_media_id": TARGET_MEDIA_ID,
        "webhook_url": f"{APP_BASE_URL}/webhook/instagram",
    }


def render_worker(entry, index):
    lane_count = 5
    lane = index % lane_count
    row = index // lane_count
    x = 170 + lane * 300 + (row % 2) * 46
    y = 230 + row * 158 + (lane % 2) * 16
    scale = 0.92 + (index % 5) * 0.08
    pace = 3.3 + (index % 6) * 0.35
    delay = (index % 9) * 0.22
    bob = 2 + (index % 3)
    species = turtle_species_for_entry(entry, index)
    return f"""
    <article
      class="creature"
      style="--x:{x}px; --y:{y}px; --scale:{scale}; --pace:{pace}s; --delay:{delay}s; --bob:{bob}px;"
      data-x="{x}"
      data-y="{y}"
      data-scale="{scale}"
      data-pace="{pace}"
      aria-label="{html.escape(species['name'])}"
    >
      <div class="creature-shadow"></div>
      <div class="creature-sprite">
        {render_turtle_svg(species, index)}
      </div>
    </article>
    """


def render_homepage(preview_count=0):
    workers = list_workers()
    if preview_count == 0 and not workers:
        preview_count = 50
    if preview_count > len(workers):
        workers = build_preview_workers(workers, preview_count)
    roster = "\n".join(render_worker(worker, index) for index, worker in enumerate(workers))
    if not roster:
        roster = """
        <div class="empty-state">
          <h3>No turtles yet.</h3>
        </div>
        """

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Turtle World</title>
  <style>
    :root {{
      --sky-top: #a7e8ff;
      --sky-bottom: #f8fdff;
      --water: #6ecdd8;
      --water-edge: #b5f0f2;
      --grass: #97d67c;
      --grass-light: #c9efa8;
      --grass-dark: #70ad58;
      --sand: #ead4a3;
      --path: #c7a77c;
      --path-dark: #a17f58;
      --tree: #4e995f;
      --tree-dark: #3d7d4d;
      --outline: #31424d;
      --shadow: rgba(31, 48, 42, 0.16);
      --cream: #fff8ec;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: "Trebuchet MS", "Avenir Next", sans-serif;
      background:
        radial-gradient(circle at 16% 10%, rgba(255,255,255,0.45) 0 80px, transparent 81px),
        radial-gradient(circle at 78% 12%, rgba(255,255,255,0.36) 0 64px, transparent 65px),
        linear-gradient(180deg, var(--sky-top) 0%, var(--sky-bottom) 34%, #bae59a 34%, #7cc465 100%);
      min-height: 100vh;
      overflow-x: hidden;
    }}
    .page {{
      width: min(1450px, calc(100% - 18px));
      margin: 0 auto;
      padding: 14px 0 26px;
    }}
    .hud {{
      position: sticky;
      top: 10px;
      z-index: 40;
      margin: 0 auto 14px;
      width: fit-content;
      padding: 10px 18px;
      background: rgba(255, 248, 236, 0.95);
      color: #496255;
      border: 3px solid #d7c9ab;
      border-radius: 999px;
      box-shadow: 0 8px 20px rgba(80, 109, 85, 0.16);
      font-size: 14px;
      letter-spacing: 0.04em;
      font-weight: 700;
    }}
    .scene-wrap {{
      position: relative;
      padding: 14px;
      background: rgba(255, 255, 255, 0.26);
      border: 0;
      border-radius: 28px;
      box-shadow: 0 18px 40px rgba(71, 110, 83, 0.18);
    }}
    .viewport {{
      width: 100%;
      height: min(84vh, 980px);
      overflow: auto;
      border: 4px solid rgba(255,255,255,0.55);
      border-radius: 24px;
      background: linear-gradient(180deg, #c8efff 0%, #f3fdff 18%, #d0eeab 18%, #8dcb6a 100%);
      scroll-behavior: smooth;
    }}
    .viewport::-webkit-scrollbar {{
      width: 14px;
      height: 14px;
    }}
    .viewport::-webkit-scrollbar-thumb {{
      background: #607087;
      border: 3px solid #e3eef8;
    }}
    .world {{
      position: relative;
      width: 2200px;
      height: 2100px;
      margin: 0;
      background:
        radial-gradient(circle at 20% 24%, rgba(255,255,255,0.18) 0 120px, transparent 121px),
        radial-gradient(circle at 74% 20%, rgba(255,255,255,0.16) 0 90px, transparent 91px),
        radial-gradient(circle at 42% 68%, rgba(255,255,255,0.12) 0 110px, transparent 111px),
        linear-gradient(180deg, #9bdd78 0%, #84cb65 100%);
    }}
    .pond {{
      position: absolute;
      border: 5px solid rgba(61, 113, 126, 0.38);
      border-radius: 48% 52% 45% 55% / 56% 44% 56% 44%;
      background:
        radial-gradient(circle at 28% 30%, rgba(255,255,255,0.5) 0 36px, transparent 37px),
        linear-gradient(180deg, #aaf3ef 0%, var(--water) 74%, #4ca0ad 100%);
      box-shadow: inset 0 0 0 10px var(--water-edge), 0 12px 30px rgba(67, 140, 150, 0.18);
      z-index: 2;
    }}
    .pond::after {{
      content: "";
      position: absolute;
      inset: 14% 18%;
      border-radius: inherit;
      border: 3px dashed rgba(255,255,255,0.34);
      opacity: 0.8;
    }}
    .path {{
      position: absolute;
      border: 4px solid rgba(132, 102, 67, 0.35);
      border-radius: 999px;
      background:
        linear-gradient(180deg, #e2c79c 0%, #c7a77c 100%);
      box-shadow: inset 0 2px 0 rgba(255,255,255,0.24), 0 10px 24px rgba(113, 86, 54, 0.12);
      z-index: 3;
    }}
    .grove {{
      position: absolute;
      z-index: 4;
      filter: drop-shadow(0 10px 12px rgba(57, 84, 59, 0.18));
    }}
    .tree {{
      position: absolute;
      width: 54px;
      height: 54px;
      border: 0;
      border-radius: 999px;
      background:
        radial-gradient(circle at 35% 30%, #83d68d 0 18px, transparent 18px),
        radial-gradient(circle at 60% 58%, #5eb86c 0 16px, transparent 17px),
        linear-gradient(180deg, #6bc479 0%, var(--tree) 100%);
    }}
    .tree::after {{
      content: "";
      position: absolute;
      left: 21px;
      bottom: -14px;
      width: 12px;
      height: 18px;
      background: #7f5731;
      border-radius: 8px;
      box-shadow: 0 0 0 3px rgba(86, 57, 33, 0.15);
    }}
    .rock {{
      position: absolute;
      width: 36px;
      height: 24px;
      border: 0;
      border-radius: 18px;
      background: linear-gradient(180deg, #e5e2d7 0%, #b9b3a8 100%);
      box-shadow: 0 6px 12px rgba(83, 91, 84, 0.15);
      z-index: 5;
    }}
    .flower-patch {{
      position: absolute;
      width: 120px;
      height: 90px;
      z-index: 6;
    }}
    .flower {{
      position: absolute;
      width: 18px;
      height: 18px;
      border-radius: 999px;
      background: radial-gradient(circle, #fffbe8 0 28%, var(--petal) 29% 100%);
      box-shadow: 0 0 0 3px rgba(255,255,255,0.28);
    }}
    .flower::after {{
      content: "";
      position: absolute;
      left: 7px;
      top: 16px;
      width: 4px;
      height: 12px;
      background: #6aa45d;
      border-radius: 4px;
    }}
    .worker-layer {{
      position: relative;
      z-index: 15;
      height: 100%;
    }}
    .creature {{
      position: absolute;
      left: var(--x);
      top: var(--y);
      width: 140px;
      height: 106px;
      transform: scale(var(--scale));
      transform-origin: center center;
      transition-property: left, top;
      transition-timing-function: linear;
    }}
    .creature-shadow {{
      position: absolute;
      left: 28px;
      top: 72px;
      width: 80px;
      height: 18px;
      background: var(--shadow);
      border-radius: 999px;
      filter: blur(3px);
    }}
    .creature-sprite {{
      position: relative;
      width: 132px;
      height: 92px;
      transform-origin: center bottom;
    }}
    .creature.is-walking .creature-sprite {{
      animation: walk-bob 0.55s ease-in-out infinite;
    }}
    .creature.is-idle .creature-sprite {{
      animation: idle-bob 2.2s ease-in-out infinite;
    }}
    .creature.is-walking .creature-shadow {{
      animation: shadow-walk 0.55s ease-in-out infinite;
    }}
    .creature.is-idle .creature-shadow {{
      animation: shadow-idle 2.2s ease-in-out infinite;
    }}
    .creature.facing-left .creature-sprite {{
      transform: scaleX(-1);
    }}
    .creature-sprite svg {{
      width: 100%;
      height: 100%;
      overflow: visible;
    }}
    .leg-front-a,
    .leg-front-b,
    .leg-back-a,
    .leg-back-b,
    .body-bob {{
      transform-box: fill-box;
      transform-origin: center top;
    }}
    .leg-front-a,
    .leg-back-b {{
      animation: leg-swing-a 0.6s linear infinite;
    }}
    .leg-front-b,
    .leg-back-a {{
      animation: leg-swing-b 0.6s linear infinite;
    }}
    .head-bob {{
      transform-box: fill-box;
      transform-origin: left center;
      animation: head-bob 0.8s ease-in-out infinite;
    }}
    .shell-bob {{
      transform-box: fill-box;
      transform-origin: center bottom;
      animation: shell-rise 0.8s ease-in-out infinite;
    }}
    .empty-state {{
      position: relative;
      z-index: 3;
      max-width: 280px;
      margin: 180px auto 0;
      padding: 18px;
      text-align: center;
      background: #fffdf5;
      border: 4px solid var(--outline);
      box-shadow: 0 8px 0 rgba(38, 50, 67, 0.32);
    }}
    .empty-state h3 {{
      margin: 0;
      font-size: 18px;
    }}
    @keyframes walk-bob {{
      0%, 100% {{ transform: translateY(0); }}
      50% {{ transform: translateY(calc(-1 * var(--bob))); }}
    }}
    @keyframes idle-bob {{
      0%, 100% {{ transform: translateY(0); }}
      50% {{ transform: translateY(-2px); }}
    }}
    @keyframes shadow-walk {{
      0%, 100% {{ transform: scaleX(1); opacity: 0.18; }}
      50% {{ transform: scaleX(0.9); opacity: 0.12; }}
    }}
    @keyframes shadow-idle {{
      0%, 100% {{ transform: scaleX(1); opacity: 0.16; }}
      50% {{ transform: scaleX(0.95); opacity: 0.13; }}
    }}
    @keyframes leg-swing-a {{
      0%, 100% {{ transform: rotate(16deg) translateY(0); }}
      50% {{ transform: rotate(-16deg) translateY(3px); }}
    }}
    @keyframes leg-swing-b {{
      0%, 100% {{ transform: rotate(-14deg) translateY(3px); }}
      50% {{ transform: rotate(16deg) translateY(0); }}
    }}
    @keyframes head-bob {{
      0%, 100% {{ transform: translateY(0); }}
      50% {{ transform: translateY(-2px); }}
    }}
    @keyframes shell-rise {{
      0%, 100% {{ transform: translateY(0); }}
      50% {{ transform: translateY(-1px); }}
    }}
    @media (max-width: 980px) {{
      .world {{ width: 1600px; height: 2200px; }}
      .creature {{ width: 120px; }}
      .creature-sprite {{ width: 112px; height: 80px; }}
    }}
  </style>
</head>
<body>
  <main class="page">
    <section class="hud">Turtle Crossing</section>

    <section class="scene-wrap">
      <div class="viewport" id="viewport">
      <div class="world" id="world" data-world-width="2200" data-world-height="2100">
        <div class="pond" style="left:120px; top:110px; width:580px; height:300px;"></div>
        <div class="pond" style="left:980px; top:170px; width:720px; height:360px;"></div>
        <div class="pond" style="left:390px; top:1280px; width:520px; height:300px;"></div>
        <div class="pond" style="left:1360px; top:1390px; width:480px; height:280px;"></div>

        <div class="path" style="left:120px; top:520px; width:1820px; height:74px;"></div>
        <div class="path" style="left:180px; top:880px; width:1700px; height:74px;"></div>
        <div class="path" style="left:110px; top:1230px; width:1560px; height:74px;"></div>
        <div class="path" style="left:360px; top:1620px; width:1540px; height:74px;"></div>
        <div class="path" style="left:420px; top:360px; width:82px; height:1280px; transform: rotate(90deg); transform-origin: left top;"></div>

        <div class="grove" style="left:90px; top:690px;">
          <div class="tree" style="left:0; top:0;"></div>
          <div class="tree" style="left:56px; top:18px;"></div>
          <div class="tree" style="left:26px; top:58px;"></div>
        </div>
        <div class="grove" style="left:1710px; top:720px;">
          <div class="tree" style="left:0; top:0;"></div>
          <div class="tree" style="left:62px; top:24px;"></div>
          <div class="tree" style="left:18px; top:70px;"></div>
        </div>
        <div class="grove" style="left:1120px; top:1060px;">
          <div class="tree" style="left:0; top:0;"></div>
          <div class="tree" style="left:64px; top:16px;"></div>
          <div class="tree" style="left:26px; top:62px;"></div>
        </div>

        <div class="rock" style="left:830px; top:702px;"></div>
        <div class="rock" style="left:890px; top:732px;"></div>
        <div class="rock" style="left:940px; top:706px;"></div>
        <div class="rock" style="left:1210px; top:1680px;"></div>
        <div class="rock" style="left:1270px; top:1708px;"></div>

        <div class="flower-patch" style="left:760px; top:340px;">
          <div class="flower" style="left:0; top:10px; --petal:#ffb0c6;"></div>
          <div class="flower" style="left:24px; top:34px; --petal:#ffd56d;"></div>
          <div class="flower" style="left:50px; top:6px; --petal:#ffb0c6;"></div>
          <div class="flower" style="left:82px; top:42px; --petal:#9fd9ff;"></div>
        </div>
        <div class="flower-patch" style="left:1490px; top:820px;">
          <div class="flower" style="left:8px; top:6px; --petal:#ffb0c6;"></div>
          <div class="flower" style="left:32px; top:40px; --petal:#aee56b;"></div>
          <div class="flower" style="left:64px; top:16px; --petal:#ffd56d;"></div>
          <div class="flower" style="left:92px; top:46px; --petal:#9fd9ff;"></div>
        </div>
        <div class="flower-patch" style="left:260px; top:1500px;">
          <div class="flower" style="left:0; top:20px; --petal:#ffb0c6;"></div>
          <div class="flower" style="left:36px; top:0; --petal:#9fd9ff;"></div>
          <div class="flower" style="left:62px; top:38px; --petal:#ffd56d;"></div>
          <div class="flower" style="left:92px; top:14px; --petal:#aee56b;"></div>
        </div>

        <div class="worker-layer">{roster}</div>
      </div>
      </div>
    </section>
  </main>
  <script>
    (() => {{
      const viewport = document.getElementById('viewport');
      const world = document.getElementById('world');
      if (viewport) {{
        viewport.scrollLeft = 420;
        viewport.scrollTop = 260;
      }}
      if (!world) return;

      const creatures = Array.from(world.querySelectorAll('.creature'));
      const worldWidth = Number(world.dataset.worldWidth || 2200);
      const worldHeight = Number(world.dataset.worldHeight || 2100);
      const marginX = 110;
      const marginY = 120;

      const destinations = [
        [180, 230], [520, 260], [860, 240], [1280, 280], [1710, 310],
        [240, 540], [640, 560], [1080, 560], [1500, 560], [1860, 560],
        [220, 900], [620, 910], [1020, 920], [1410, 920], [1820, 900],
        [180, 1260], [560, 1270], [980, 1260], [1370, 1260], [1700, 1240],
        [280, 1640], [700, 1640], [1120, 1660], [1520, 1650], [1860, 1620],
        [360, 1920], [860, 1910], [1380, 1910], [1760, 1880],
      ];

      const clamp = (value, min, max) => Math.max(min, Math.min(max, value));

      const chooseDestination = (creature, currentX, currentY) => {{
        let best = destinations[Math.floor(Math.random() * destinations.length)];
        if (Math.random() < 0.45) {{
          best = [
            marginX + Math.random() * (worldWidth - marginX * 2),
            marginY + Math.random() * (worldHeight - marginY * 2),
          ];
        }}
        const jitterX = (Math.random() - 0.5) * 130;
        const jitterY = (Math.random() - 0.5) * 90;
        return {{
          x: clamp(best[0] + jitterX, marginX, worldWidth - marginX),
          y: clamp(best[1] + jitterY, marginY, worldHeight - marginY),
        }};
      }};

      const roam = (creature) => {{
        const state = creature._state || {{
          x: Number(creature.dataset.x || 0),
          y: Number(creature.dataset.y || 0),
        }};
        creature._state = state;

        const destination = chooseDestination(creature, state.x, state.y);
        const dx = destination.x - state.x;
        const dy = destination.y - state.y;
        const distance = Math.hypot(dx, dy);
        const duration = Math.max(6, Math.min(18, distance / 55));

        creature.classList.remove('is-idle');
        creature.classList.add('is-walking');
        creature.classList.toggle('facing-left', dx < 0);
        creature.style.transitionDuration = `${{duration}}s`;
        creature.style.left = `${{destination.x}}px`;
        creature.style.top = `${{destination.y}}px`;

        state.x = destination.x;
        state.y = destination.y;

        window.setTimeout(() => {{
          creature.classList.remove('is-walking');
          creature.classList.add('is-idle');
          const pause = 600 + Math.random() * 2200;
          window.setTimeout(() => roam(creature), pause);
        }}, duration * 1000);
      }};

      creatures.forEach((creature, index) => {{
        creature.classList.add('is-idle');
        creature.style.left = `${{creature.dataset.x}}px`;
        creature.style.top = `${{creature.dataset.y}}px`;
        window.setTimeout(() => roam(creature), 400 + index * 90);
      }});
    }})();
  </script>
</body>
</html>
"""


TURTLE_SPECIES = [
    ("Aldabra Giant Tortoise", "#586f3f", "#a2b95b", "#d7cf9b"),
    ("Leopard Tortoise", "#dbc56e", "#66522f", "#f8eab0"),
    ("Sulcata Tortoise", "#8f7a4f", "#c4b26f", "#e8dda8"),
    ("Red-Footed Tortoise", "#57462d", "#d79b33", "#d35e3d"),
    ("Yellow-Footed Tortoise", "#625237", "#d0b447", "#f0de8e"),
    ("Greek Tortoise", "#746447", "#baa36b", "#ead8a4"),
    ("Hermann's Tortoise", "#796147", "#cfbc68", "#f1e7a8"),
    ("Indian Star Tortoise", "#433726", "#d8b15f", "#f6ecb1"),
    ("Radiated Tortoise", "#33281e", "#d6c766", "#fff4b5"),
    ("Pancake Tortoise", "#7a6046", "#b98554", "#e4c29c"),
    ("Desert Tortoise", "#7a6c4f", "#bbaa79", "#ebe2ba"),
    ("Gopher Tortoise", "#766a53", "#99876d", "#d6c89f"),
    ("Marginated Tortoise", "#4e4338", "#8d7b63", "#cabb95"),
    ("Russian Tortoise", "#70614b", "#b39b67", "#dfcea4"),
    ("Galapagos Tortoise", "#575141", "#7f775e", "#cbc4ab"),
    ("Egyptian Tortoise", "#b59a64", "#e2cf96", "#f6ebbf"),
    ("Texas Tortoise", "#67543f", "#a98964", "#d8bf95"),
    ("Forsten's Tortoise", "#5e5039", "#a88c58", "#e0d5a8"),
    ("Elongated Tortoise", "#7c693f", "#c6a75d", "#e8d58f"),
    ("Burmese Mountain Tortoise", "#4a5830", "#95a659", "#d4dc9b"),
    ("Green Sea Turtle", "#4e835b", "#88bd88", "#c5e5c4"),
    ("Loggerhead Sea Turtle", "#8b6a43", "#b98756", "#e1b783"),
    ("Leatherback Sea Turtle", "#3e4c55", "#6b8591", "#b8c7cf"),
    ("Hawksbill Sea Turtle", "#5b6d38", "#b79854", "#ecd69b"),
    ("Olive Ridley Turtle", "#5a7250", "#95ad73", "#dce7c2"),
    ("Kemp's Ridley Turtle", "#6a7e57", "#a6bf7b", "#e5efc6"),
    ("Flatback Turtle", "#7d7a67", "#b2ad90", "#ece4c0"),
    ("Pig-Nosed Turtle", "#6f7e69", "#9eb890", "#dbe7d7"),
    ("Alligator Snapping Turtle", "#46513d", "#788566", "#c4ceab"),
    ("Common Snapping Turtle", "#536049", "#7a8a67", "#c6cfae"),
    ("Painted Turtle", "#475c38", "#95a863", "#f4c14a"),
    ("Red-Eared Slider", "#566c46", "#8eab67", "#d14134"),
    ("Box Turtle", "#5f4d36", "#b98a48", "#f6ce75"),
    ("Wood Turtle", "#5d5139", "#a27a49", "#d9b47d"),
    ("Blanding's Turtle", "#4e5b2f", "#95aa4d", "#f6dd7b"),
    ("Spotted Turtle", "#3d4533", "#747f5b", "#ffe06e"),
    ("Mata Mata", "#5a4b34", "#8c7755", "#bea17e"),
    ("Map Turtle", "#5b6145", "#9aaa74", "#f1de8a"),
    ("Musk Turtle", "#4c5540", "#7e8a63", "#d1d9ae"),
    ("Diamondback Terrapin", "#66706a", "#98a19a", "#dbe0db"),
    ("Chinese Softshell Turtle", "#7f8068", "#b3b08b", "#ece0bf"),
    ("Florida Cooter", "#4e6840", "#92b46a", "#f5de73"),
    ("River Cooter", "#5b7144", "#9eb966", "#ebdd89"),
    ("Yellow-Bellied Slider", "#586f4a", "#a2bc69", "#f4e87d"),
    ("Bog Turtle", "#4a4f3a", "#7d845d", "#d7d0a9"),
    ("Chicken Turtle", "#60744e", "#a9c177", "#f0ebc3"),
    ("Terrapin of the Marsh", "#4e6959", "#88ab8f", "#dae8cf"),
    ("Black Marsh Turtle", "#323b31", "#556750", "#afc49e"),
    ("Speckled Forest Tortoise", "#5b4f3e", "#a58f6d", "#e5d2a9"),
    ("Sunset Dune Tortoise", "#7c6640", "#c8a66a", "#f3db9d"),
]


def turtle_species_for_entry(entry, index):
    comment_id = entry.get("comment_id", "")
    if comment_id.startswith("preview-"):
        try:
            species_index = (int(comment_id.split("-", 1)[1]) - 1) % len(TURTLE_SPECIES)
        except ValueError:
            species_index = index % len(TURTLE_SPECIES)
        digest = hashlib.sha256(f"{comment_id}:{index}".encode("utf-8")).hexdigest()
    else:
        seed = f"{comment_id}:{entry.get('username', '')}:{index}"
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
        species_index = int(digest[:8], 16) % len(TURTLE_SPECIES)
    name, base_shell, base_body, base_accent = TURTLE_SPECIES[species_index]
    spot_pattern = ["spots", "rings", "bands", "plates", "scutes"][int(digest[8:10], 16) % 5]
    facing = "transform: scaleX(-1);" if int(digest[10:12], 16) % 5 == 0 else ""
    shell = derive_shell_color(digest, base_shell, 0)
    shell_shadow = derive_shell_color(digest, base_shell, 6, lightness_shift=-12)
    body = derive_shell_color(digest, base_body, 12, saturation_shift=-4, lightness_shift=3)
    accent = derive_shell_color(digest, base_accent, 18, saturation_shift=10, lightness_shift=8)
    blush = derive_shell_color(digest, "#f4b0a6", 24, saturation_shift=4, lightness_shift=3)
    return {
        "name": name,
        "shell": shell,
        "shell_shadow": shell_shadow,
        "body": body,
        "accent": accent,
        "blush": blush,
        "pattern": spot_pattern,
        "style": facing,
        "digest": digest,
    }


def render_turtle_svg(species, index):
    pattern_markup = render_shell_pattern(species["pattern"], species["accent"])
    return f"""
    <svg viewBox="0 0 180 120" role="img" aria-label="{html.escape(species['name'])}" style="{species['style']}">
      <g class="leg-back-a">
        <ellipse cx="62" cy="87" rx="11" ry="18" fill="{species['body']}" stroke="#31424d" stroke-width="3.5" />
      </g>
      <g class="leg-back-b">
        <ellipse cx="96" cy="88" rx="11" ry="18" fill="{species['body']}" stroke="#31424d" stroke-width="3.5" />
      </g>
      <g class="body-bob">
        <ellipse cx="86" cy="64" rx="48" ry="20" fill="{species['body']}" opacity="0.94" />
      </g>
      <g class="shell-bob">
        <ellipse cx="86" cy="56" rx="48" ry="33" fill="{species['shell']}" stroke="#31424d" stroke-width="4.5" />
        <ellipse cx="86" cy="64" rx="42" ry="21" fill="{species['shell_shadow']}" opacity="0.42" />
        <ellipse cx="86" cy="50" rx="22" ry="10" fill="rgba(255,255,255,0.16)" />
        {pattern_markup}
      </g>
      <g class="head-bob">
        <ellipse cx="140" cy="56" rx="22" ry="17" fill="{species['body']}" stroke="#31424d" stroke-width="4" />
        <circle cx="149" cy="51" r="3.8" fill="#24343f" />
        <circle cx="150" cy="50" r="1.1" fill="#ffffff" />
        <path d="M151 62 Q145 66 137 61" fill="none" stroke="#24343f" stroke-width="2.8" stroke-linecap="round" />
        <circle cx="134" cy="62" r="1.7" fill="{species['blush']}" opacity="0.78" />
      </g>
      <path d="M124 55 C116 51 112 49 104 49" fill="none" stroke="#31424d" stroke-width="4" stroke-linecap="round" />
      <path d="M41 57 Q28 62 18 58" fill="none" stroke="#31424d" stroke-width="4" stroke-linecap="round" />
      <g class="leg-front-a">
        <ellipse cx="118" cy="85" rx="11" ry="18" fill="{species['body']}" stroke="#31424d" stroke-width="3.5" />
      </g>
      <g class="leg-front-b">
        <ellipse cx="80" cy="90" rx="11" ry="18" fill="{species['body']}" stroke="#31424d" stroke-width="3.5" />
      </g>
    </svg>
    """


def render_shell_pattern(pattern, accent):
    if pattern == "scutes":
        return f"""
        <path d="M55 49 Q67 38 80 47 Q71 60 58 58 Z" fill="{accent}" opacity="0.95" stroke="#31424d" stroke-width="2.5" />
        <path d="M79 42 Q92 34 105 45 Q97 60 82 57 Z" fill="{accent}" opacity="0.88" stroke="#31424d" stroke-width="2.5" />
        <path d="M104 47 Q117 41 125 53 Q116 67 103 62 Z" fill="{accent}" opacity="0.92" stroke="#31424d" stroke-width="2.5" />
        <path d="M69 63 Q82 54 93 64 Q86 79 71 77 Z" fill="{accent}" opacity="0.9" stroke="#31424d" stroke-width="2.5" />
        """
    if pattern == "rings":
        return f"""
        <ellipse cx="73" cy="54" rx="10" ry="8" fill="none" stroke="{accent}" stroke-width="4" />
        <ellipse cx="97" cy="60" rx="12" ry="9" fill="none" stroke="{accent}" stroke-width="4" />
        <ellipse cx="85" cy="71" rx="13" ry="8" fill="none" stroke="{accent}" stroke-width="4" />
        """
    if pattern == "bands":
        return f"""
        <path d="M51 48 Q84 35 120 48" fill="none" stroke="{accent}" stroke-width="6" />
        <path d="M46 60 Q82 48 124 60" fill="none" stroke="{accent}" stroke-width="6" />
        <path d="M51 72 Q86 61 118 74" fill="none" stroke="{accent}" stroke-width="6" />
        """
    if pattern == "plates":
        return f"""
        <path d="M63 44 L79 38 L95 44 L89 58 L69 58 Z" fill="{accent}" stroke="#20303d" stroke-width="3" />
        <path d="M88 46 L104 41 L116 52 L108 64 L91 61 Z" fill="{accent}" stroke="#20303d" stroke-width="3" />
        <path d="M67 61 L85 61 L94 76 L74 80 L61 70 Z" fill="{accent}" stroke="#20303d" stroke-width="3" />
        """
    return f"""
    <circle cx="69" cy="51" r="5" fill="{accent}" />
    <circle cx="94" cy="50" r="5" fill="{accent}" />
    <circle cx="82" cy="66" r="6" fill="{accent}" />
    <circle cx="105" cy="67" r="5" fill="{accent}" />
    """


def derive_shell_color(digest, base_hex, offset, saturation_shift=0, lightness_shift=0):
    red = int(digest[offset:offset + 2], 16)
    green = int(digest[offset + 2:offset + 4], 16)
    blue = int(digest[offset + 4:offset + 6], 16)
    base_red, base_green, base_blue = hex_to_rgb(base_hex)
    mixed_red = clamp_channel((base_red * 0.58) + (red * 0.42))
    mixed_green = clamp_channel((base_green * 0.58) + (green * 0.42))
    mixed_blue = clamp_channel((base_blue * 0.58) + (blue * 0.42))
    hue, lightness, saturation = rgb_to_hls(
        mixed_red / 255.0,
        mixed_green / 255.0,
        mixed_blue / 255.0,
    )
    saturation = min(1.0, max(0.12, saturation + (saturation_shift / 100.0)))
    lightness = min(0.82, max(0.18, lightness + (lightness_shift / 100.0)))
    adjusted_red, adjusted_green, adjusted_blue = hls_to_rgb(hue, lightness, saturation)
    return rgb_to_hex(
        clamp_channel(adjusted_red * 255),
        clamp_channel(adjusted_green * 255),
        clamp_channel(adjusted_blue * 255),
    )


def hex_to_rgb(hex_color):
    color = hex_color.lstrip("#")
    return int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16)


def rgb_to_hex(red, green, blue):
    return f"#{int(red):02x}{int(green):02x}{int(blue):02x}"


def clamp_channel(value):
    return max(0, min(255, int(round(value))))


def district_for_major(major_text, index):
    text = major_text.lower()
    if any(word in text for word in ["nursing", "health", "biology", "medical"]):
        return {"slug": "health", "motion": "hop", "shift_x": -180, "shift_y": 0}
    if any(word in text for word in ["business", "finance", "accounting", "economics"]):
        return {"slug": "finance", "motion": "pace", "shift_x": 40, "shift_y": -30}
    if any(word in text for word in ["design", "art", "media", "marketing", "film"]):
        return {"slug": "creative", "motion": "idle", "shift_x": 250, "shift_y": 20}
    if any(word in text for word in ["computer", "software", "engineering", "data", "it"]):
        return {"slug": "engineering", "motion": "pace", "shift_x": -10, "shift_y": 230}
    if any(word in text for word in ["science", "research", "chemistry", "physics"]):
        return {"slug": "research", "motion": "hop", "shift_x": 210, "shift_y": 300}
    motions = ["idle", "pace", "hop"]
    return {"slug": "general", "motion": motions[index % len(motions)], "shift_x": 80, "shift_y": 120}


def build_preview_workers(existing_workers, target_count):
    preview = list(existing_workers)
    majors = ["nursing", "business", "computer science", "marketing", "biology", "finance"]
    usernames = [
        "ash", "misty", "brock", "may", "dawn", "serena", "iris", "tracey",
        "max", "lucas", "lyra", "barry", "nate", "rosa", "gladion", "marnie",
    ]
    while len(preview) < target_count:
        idx = len(preview) + 1
        major = majors[idx % len(majors)]
        dex_number, pokemon_name = assign_pokemon(f"preview{idx}", f"preview-{idx}")
        matched_job, _ = best_job_for_major(major)
        preview.append(
            {
                "username": f"{usernames[idx % len(usernames)]}{idx}",
                "comment_id": f"preview-{idx}",
                "media_id": TARGET_MEDIA_ID,
                "major_text": major,
                "matched_job_title": matched_job["title"],
                "matched_job_company": matched_job["company"],
                "matched_job_summary": matched_job["summary"],
                "matched_job_url": matched_job.get("url", ""),
                "pokemon_name": pokemon_name,
                "pokemon_dex": dex_number,
                "outfit_theme": "office fit",
                "outfit_label": "Preview",
                "outfit_prop": "portfolio",
                "accent_color": "#8d99ae",
            }
        )
    return preview


def pokemon_sprite_url(dex_number, name):
    if not dex_number:
        digits = "".join(ch for ch in name if ch.isdigit())
        dex_number = int(digits) if digits else 25
    return (
        "https://raw.githubusercontent.com/PokeAPI/sprites/master/"
        f"sprites/pokemon/{dex_number}.png"
    )


def render_major_link(entry, major_text):
    job_url = (entry.get("matched_job_url") or "").strip()
    if job_url.startswith("http://") or job_url.startswith("https://"):
        safe_url = html.escape(job_url, quote=True)
        return f'<a class="worker-major" href="{safe_url}" target="_blank" rel="noreferrer">{major_text}</a>'
    return f'<span class="worker-major is-static">{major_text}</span>'


def parse_body(handler):
    length = int(handler.headers.get("Content-Length", "0"))
    raw = handler.rfile.read(length) if length else b""
    if not raw:
        return {}

    content_type = handler.headers.get("Content-Type", "")
    if "application/json" in content_type:
        return json.loads(raw.decode("utf-8"))
    if "application/x-www-form-urlencoded" in content_type:
        parsed = parse_qs(raw.decode("utf-8"))
        return {key: values[0] for key, values in parsed.items()}
    return {"raw": raw.decode("utf-8")}


def extract_comment_events(payload):
    events = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            if change.get("field") != "comments":
                continue

            media_id = str(value.get("media_id", ""))
            comment_id = str(value.get("id", ""))
            username = value.get("from", {}).get("username") or value.get("username", "unknown_user")
            major_text = value.get("text", "")

            if media_id and comment_id and major_text is not None:
                events.append(
                    {
                        "media_id": media_id,
                        "comment_id": comment_id,
                        "username": username,
                        "major_text": major_text,
                    }
                )
    return events


class AppHandler(BaseHTTPRequestHandler):
    def _send_json(self, payload, status=HTTPStatus.OK):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_html(self, body, status=HTTPStatus.OK):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, location):
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", location)
        self.end_headers()

    def log_message(self, format, *args):
        return

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/":
            params = parse_qs(parsed.query)
            preview_count = 0
            try:
                preview_count = max(0, min(500, int(params.get("preview", ["0"])[0])))
            except ValueError:
                preview_count = 0
            self._send_html(render_homepage(preview_count=preview_count))
            return

        if parsed.path == "/api/workers":
            self._send_json({"items": list_workers(), "status": setup_status()})
            return

        if parsed.path == "/webhook/instagram":
            params = parse_qs(parsed.query)
            mode = params.get("hub.mode", [""])[0]
            verify_token = params.get("hub.verify_token", [""])[0]
            challenge = params.get("hub.challenge", [""])[0]

            if mode == "subscribe" and verify_token == VERIFY_TOKEN:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(challenge.encode("utf-8"))
                return

            self._send_json({"error": "Verification failed"}, status=HTTPStatus.FORBIDDEN)
            return

        self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    def do_POST(self):
        parsed = urlparse(self.path)

        if parsed.path == "/webhook/instagram":
            payload = parse_body(self)
            processed = []
            for event in extract_comment_events(payload):
                if event["media_id"] != TARGET_MEDIA_ID:
                    continue
                item, created, feed_error = create_worker(
                    username=event["username"],
                    comment_id=event["comment_id"],
                    media_id=event["media_id"],
                    major_text=event["major_text"],
                )
                processed.append({"created": created, "item": item, "feed_error": feed_error})

            self._send_json({"ok": True, "processed": processed})
            return

        if parsed.path == "/simulate":
            payload = parse_body(self)
            username = payload.get("username", "").strip() or f"user{random.randint(100, 999)}"
            major_text = payload.get("major_text", "").strip() or "business"
            comment_id = payload.get("comment_id", "").strip() or f"sim-{random.randint(100000, 999999)}"
            media_id = payload.get("media_id", "").strip() or TARGET_MEDIA_ID

            if media_id != TARGET_MEDIA_ID:
                self._send_json(
                    {"ok": False, "error": f"media_id must match configured target {TARGET_MEDIA_ID}"},
                    status=HTTPStatus.BAD_REQUEST,
                )
                return

            item, created, feed_error = create_worker(username, comment_id, media_id, major_text)
            if self.headers.get("Content-Type", "").startswith("application/x-www-form-urlencoded"):
                self._redirect("/")
                return
            self._send_json({"ok": True, "created": created, "item": item, "feed_error": feed_error})
            return

        if parsed.path == "/refresh-jobs":
            jobs, error = fetch_jobs(force=True)
            self._send_json({"ok": bool(jobs), "count": len(jobs), "error": error})
            return

        self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)


def main():
    init_db()
    fetch_jobs()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), AppHandler)
    print(f"Listening on http://localhost:{PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
