"""
Nicos Weg -> Markdown, one level at a time (personal study use only)

Saves everything text-based from each lesson of a Nicos Weg level (DW Learn German):
every tab (video/dialogue, vocabulary, grammar, exercises), transcripts/manuscripts,
linked grammar pages, and any PDF worksheets. Videos and audio are NOT downloaded.
Do not republish the output.

Setup (once):
    python -m pip install playwright
    python -m playwright install chromium

Run:
    python nicos_weg_scraper.py --level A2 --limit 3 --show   # test on 3 lessons
    python nicos_weg_scraper.py --level A2                    # full A2

Output (for A2):
    nicos_weg_A2/lessons/001_<title>.md   one file per lesson
    nicos_weg_A2/pdfs/                    any PDF worksheets/manuscripts found
    nicos_weg_A2/nicos_weg_A2_all.md      everything combined (upload this one)
    nicos_weg_A2/progress.json            lets you resume if it stops
"""

import argparse
import json
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

COURSE_URL = "https://learngerman.dw.com/en/nicos-weg/c-36519789"
BASE = "https://learngerman.dw.com"
DELAY_SECONDS = 3  # be polite to DW's servers

LESSON_RE = re.compile(r"/l-\d+")
CHAPTER_RE = re.compile(r"/c-\d+")
# Sub-pages a lesson may link to (grammar explanations, exercises, etc.)
SUBPAGE_RE = re.compile(r"/(e|gr|ex|a|v|lv)-\d+")
EXERCISE_RE = re.compile(r"/e-\d+")

# Buttons/tabs worth clicking to reveal hidden content
REVEAL_WORDS = [
    "Video", "Dialog", "Dialogue", "Vocabulary", "Wortschatz", "Grammar", "Grammatik",
    "Exercise", "Exercises", "Übung", "Übungen", "Transcript", "Manuscript",
    "Manuskript", "Script", "Text", "Show more", "More", "Mehr", "Expand", "Read more",
]

NOISE = [
    "Cookie", "Privacy", "Imprint", "Legal notice", "Accessibility",
    "Log in", "Register", "Sign up", "Share", "Facebook", "Twitter",
    "WhatsApp", "Download the app", "© ", "Toggle navigation",
    "Navigation öffnen/schließen",
]


def slug(text, n=60):
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE).strip()
    return re.sub(r"\s+", "_", text)[:n] or "lesson"


def clean(text):
    lines = []
    for line in text.splitlines():
        if line.strip() in ("Footer", "DW DEUTSCH LERNEN", "DW LEARN GERMAN"):
            break  # everything after this is the site footer
        line = line.strip()
        if not line:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        if len(line) < 80 and any(n.lower() in line.lower() for n in NOISE):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def accept_cookies(page):
    for label in ["Accept", "Accept all", "Agree", "OK", "Akzeptieren"]:
        try:
            btn = page.get_by_role("button", name=re.compile(label, re.I)).first
            if btn.is_visible(timeout=1500):
                btn.click()
                return
        except Exception:
            pass


def abs_links(page, scope="body"):
    try:
        items = page.eval_on_selector_all(
            f"{scope} a[href]",
            "els => els.map(e => [e.getAttribute('href'), (e.innerText||'').trim()])",
        )
    except Exception:
        items = []
    out = []
    for href, text in items:
        if not href:
            continue
        url = urljoin(BASE, href.split("#")[0].split("?")[0])
        out.append((url, text))
    return out


def load(page, url):
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except PWTimeout:
        pass
    for _ in range(6):
        page.mouse.wheel(0, 2500)
        time.sleep(0.4)


def main_text(page):
    for sel in ["main", "article", "[role=main]", "body"]:
        el = page.query_selector(sel)
        if el:
            t = clean(el.inner_text())
            if len(t) > 100:
                return t
    return clean(page.inner_text("body"))


def find_level_url(page, level):
    """Find the course page for the requested level (e.g. A2)."""
    load(page, COURSE_URL)
    accept_cookies(page)
    want = level.lower()
    for url, text in abs_links(page):
        if not CHAPTER_RE.search(url) or url == COURSE_URL:
            continue
        if re.search(rf"\b{want}\b", text.lower()) or f"/{want}" in url.lower() or f"-{want}" in url.lower():
            return url
    return None


def collect_lessons(page, level):
    level_url = find_level_url(page, level)
    if not level_url:
        raise SystemExit(
            f"Couldn't find a {level} link on the course page.\n"
            f"Open the {level} page in your browser and run again with:\n"
            f"  python nicos_weg_scraper.py --level {level} --level-url <that URL>"
        )
    return level_url


def lessons_from_level(page, level_url):
    print(f"Level page: {level_url}")
    load(page, level_url)
    accept_cookies(page)
    lessons = [u for u, _ in abs_links(page) if LESSON_RE.search(u)]
    chapters = [u for u, _ in abs_links(page) if CHAPTER_RE.search(u) and u not in (level_url, COURSE_URL)]
    lessons = list(dict.fromkeys(lessons))

    # If the level page lists chapters rather than lessons, open each chapter
    if len(lessons) < 5 and chapters:
        for i, ch in enumerate(dict.fromkeys(chapters), 1):
            print(f"  scanning chapter {i}/{len(chapters)}")
            try:
                load(page, ch)
                for u, _ in abs_links(page):
                    if LESSON_RE.search(u) and u not in lessons:
                        lessons.append(u)
            except Exception as e:
                print(f"    skipped ({e})")
            time.sleep(DELAY_SECONDS)
    print(f"Found {len(lessons)} lessons")
    return lessons


def exercise_widgets(page):
    """Text that inner_text misses: dropdown options, input placeholders, image alt text."""
    try:
        data = page.evaluate("""() => {
            const out = [];
            document.querySelectorAll('select').forEach((s, i) => {
                if (s.closest('.video-js, [class*=vjs]')) return;
                const opts = [...s.options].map(o => o.text.trim()).filter(Boolean);
                if (opts.length) out.push(`Dropdown ${i+1}: ` + opts.join(' / '));
            });
            document.querySelectorAll('input[type=text], textarea').forEach((el, i) => {
                const ph = el.getAttribute('placeholder') || el.getAttribute('aria-label');
                if (ph) out.push(`Blank ${i+1}: ` + ph);
            });
            document.querySelectorAll('input[type=radio], input[type=checkbox]').forEach(el => {
                const lab = el.closest('label') || document.querySelector(`label[for="${el.id}"]`);
                if (lab && lab.innerText.trim()) out.push('Option: ' + lab.innerText.trim());
            });
            document.querySelectorAll('[draggable=true]').forEach(el => {
                if (el.innerText.trim()) out.push('Drag item: ' + el.innerText.trim());
            });
            document.querySelectorAll('main img[alt]').forEach(el => {
                if (el.alt.trim().length > 2) out.push('Image: ' + el.alt.trim());
            });
            return [...new Set(out)];
        }""")
        return "\n".join(data)
    except Exception:
        return ""


def reveal_and_capture(page):
    """Click tabs/toggles one by one and capture the text each reveals."""
    sections = []
    seen = set()

    def grab(label):
        t = main_text(page)
        key = hash(t)
        if key not in seen and len(t) > 50:
            seen.add(key)
            sections.append((label, t))

    grab("Main page")
    widgets = exercise_widgets(page)
    if widgets:
        sections.append(("Exercise items", widgets))
    pattern = re.compile("|".join(re.escape(w) for w in REVEAL_WORDS), re.I)
    candidates = page.locator("main [role=tab], main button, [role=tab], button[aria-expanded], main a:not([href]), main [role=button]")
    count = min(candidates.count(), 40)
    for i in range(count):
        try:
            el = candidates.nth(i)
            label = (el.inner_text(timeout=1000) or "").strip()
            if not label or len(label) > 40 or not pattern.search(label):
                continue
            if not el.is_visible(timeout=1000):
                continue
            el.click(timeout=3000)
            time.sleep(1.2)
            grab(label)
        except Exception:
            continue
    return sections


def download_pdfs(page, context, pdf_dir, prefix, lid=None):
    saved = []
    if lid and f"l-{lid}" not in page.url:
        return saved
    for url, text in abs_links(page, "main"):
        if not url.lower().split("?")[0].endswith(".pdf"):
            continue
        name = f"{prefix}_{slug(text or Path(urlparse(url).path).stem, 40)}.pdf"
        dest = pdf_dir / name
        if dest.exists():
            continue
        try:
            r = context.request.get(url, timeout=60000)
            if r.ok:
                dest.write_bytes(r.body())
                saved.append(name)
        except Exception:
            pass
    return saved


def lesson_id(url):
    m = re.search(r"/l-(\d+)", url)
    return m.group(1) if m else None


def next_url(page, lid):
    """Find where the 'Weiter'/'Next' button leads, staying inside this lesson."""
    for url, text in abs_links(page):
        if text.strip().lower() in ("weiter", "next", "nächste", "continue") and f"l-{lid}" in url:
            return url
    # fallback: 'Weiter' is a button -> click it and see if the address changes
    before = page.url
    try:
        btn = page.get_by_role("button", name=re.compile(r"^(weiter|next)$", re.I)).first
        if btn.is_visible(timeout=1500):
            btn.click()
            page.wait_for_timeout(2500)
            if page.url != before and f"l-{lid}" in page.url:
                return page.url
    except Exception:
        pass
    return None


def walk_chain(page, context, start_url, lid, idx, pdf_dir, parts, visited):
    """Follow the lesson's step chain (1/12, 2/12, ...) via the Weiter button."""
    url = start_url
    for step in range(1, 60):
        if not url or url in visited:
            break
        visited.add(url)
        time.sleep(DELAY_SECONDS)
        load(page, url)
        title = page.title().split("|")[0].strip()
        print(f"    step {step}: {title}")
        for label, text in reveal_and_capture(page):
            parts.append(f"## Step {step}: {title} — {label}\nSource: {url}\n\n{text}")
        download_pdfs(page, context, pdf_dir, f"{idx:03d}", lid)
        url = next_url(page, lid)


def scrape_lesson(page, context, url, idx, pdf_dir, debug=False):
    lid = lesson_id(url)
    load(page, url)
    title = page.title().split("|")[0].strip()
    parts = [f"# {title}", f"Source: {url}"]
    visited = {url}

    for label, text in reveal_and_capture(page):
        parts.append(f"## Overview — {label}\n\n{text}")
    download_pdfs(page, context, pdf_dir, f"{idx:03d}", lid)

    links = abs_links(page)
    if debug:
        print("  --- links on this lesson page ---")
        for u, t in dict.fromkeys(links):
            print(f"  {u}   [{t[:50]}]")

    # only pages that belong to THIS lesson
    own = [u for u, _ in links if lid and f"l-{lid}/" in u and "learngerman.dw.com" in u]
    own = list(dict.fromkeys(own))
    steps = [u for u in own if re.search(r"/(e|gr)-\d+", u)]
    extras = [u for u in own if u not in steps]  # /lv vocab, /lm manuscript, /le ...
    print(f"  chain start: {steps[0] if steps else 'none'} | extra pages: {len(extras)}")

    # the exercise/grammar chain, starting from the first step (the 'Start' button)
    if steps:
        walk_chain(page, context, steps[0], lid, idx, pdf_dir, parts, visited)
    for u in steps[1:]:  # anything the chain skipped
        if u not in visited:
            walk_chain(page, context, u, lid, idx, pdf_dir, parts, visited)

    names = {"lv": "Wortschatz (vocabulary)", "lm": "Manuskript (script)", "le": "Lektion extra"}
    for u in extras:
        if u in visited:
            continue
        visited.add(u)
        time.sleep(DELAY_SECONDS)
        try:
            load(page, u)
            tag = u.rstrip("/").split("/")[-1]
            label = names.get(tag, tag)
            print(f"    extra: {label}")
            for sub_label, text in reveal_and_capture(page):
                parts.append(f"## {label} — {sub_label}\nSource: {u}\n\n{text}")
            download_pdfs(page, context, pdf_dir, f"{idx:03d}", lid)
        except Exception as e:
            parts.append(f"## (could not load {u}: {e})")

    pdfs = sorted(p.name for p in pdf_dir.glob(f"{idx:03d}_*.pdf"))
    if pdfs:
        parts.append("## PDFs saved\n\n" + "\n".join(f"- pdfs/{p}" for p in pdfs))
    return title, "\n\n".join(parts) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--level", default="A2", help="A1, A2 or B1 (default A2)")
    ap.add_argument("--level-url", default="", help="paste the level page URL if auto-detect fails")
    ap.add_argument("--limit", type=int, default=0, help="only scrape the first N lessons")
    ap.add_argument("--show", action="store_true", help="show the browser window")
    ap.add_argument("--debug", action="store_true", help="print every link found on each lesson page")
    ap.add_argument("--redo", action="store_true", help="re-scrape lessons already saved")
    args = ap.parse_args()

    level = args.level.upper()
    out = Path(f"nicos_weg_{level}")
    lesson_dir, pdf_dir = out / "lessons", out / "pdfs"
    lesson_dir.mkdir(parents=True, exist_ok=True)
    pdf_dir.mkdir(parents=True, exist_ok=True)
    progress_file = out / "progress.json"
    progress = json.loads(progress_file.read_text()) if progress_file.exists() else {"urls": [], "done": {}}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.show)
        context = browser.new_context(locale="en-US")
        page = context.new_page()

        if not progress["urls"]:
            level_url = args.level_url or collect_lessons(page, level)
            progress["urls"] = lessons_from_level(page, level_url)
            progress_file.write_text(json.dumps(progress, indent=2))

        urls = progress["urls"][: args.limit] if args.limit else progress["urls"]
        for i, url in enumerate(urls, 1):
            if url in progress["done"] and not args.redo:
                continue
            try:
                title, md = scrape_lesson(page, context, url, i, pdf_dir, args.debug)
                fname = f"{i:03d}_{slug(title)}.md"
                (lesson_dir / fname).write_text(md, encoding="utf-8")
                progress["done"][url] = fname
                progress_file.write_text(json.dumps(progress, indent=2))
                print(f"[{i}/{len(urls)}] {title}")
            except Exception as e:
                print(f"[{i}/{len(urls)}] FAILED {url}: {e}")
            time.sleep(DELAY_SECONDS)

        browser.close()

    files = sorted(lesson_dir.glob("*.md"))
    combined = "\n\n---\n\n".join(f.read_text(encoding="utf-8") for f in files)
    (out / f"nicos_weg_{level}_all.md").write_text(combined, encoding="utf-8")
    print(f"\nDone: {len(files)} lessons -> {out / f'nicos_weg_{level}_all.md'}")
    print(f"PDFs: {len(list(pdf_dir.glob('*.pdf')))} in {pdf_dir}")


if __name__ == "__main__":
    main()
