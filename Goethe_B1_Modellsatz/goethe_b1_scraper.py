"""
Goethe-Zertifikat B1 Modellsatz -> 4 Markdown files + Hören MP3s
(personal study use only - keep the GitHub repo PRIVATE)

Setup (once):
    python -m pip install playwright imageio-ffmpeg
    python -m playwright install chromium

Run:
    python goethe_b1_scraper.py --debug --show     # test: shows every page + link it finds
    python goethe_b1_scraper.py                    # normal run

Output (folder goethe_b1_modellsatz/):
    Lesen.md, Hoeren.md, Schreiben.md, Sprechen.md
    audio/       Hören MP3 files
    pdfs/        any PDFs linked from the pages (answer keys, transcripts, ...)
    README.md
"""

import argparse
import re
import time
from collections import deque
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

START_URL = "https://bfu.goethe.de/b1_mod/sprechen.php"
SCOPES = ("/b1_mod/", "/medien/b1_m/")   # only crawl pages under these paths
DELAY_SECONDS = 2
MAX_PAGES = 120

OUT = Path("goethe_b1_modellsatz")
AUDIO_DIR = OUT / "audio"
PDF_DIR = OUT / "pdfs"
DEBUG_DIR = OUT / "_debug_html"

SKILLS = {
    "Lesen": ["lesen", "lese"],
    "Hoeren": ["hoeren", "horen", "hören", "hoer", "hör"],
    "Schreiben": ["schreiben", "schreib"],
    "Sprechen": ["sprechen", "sprech"],
}

# audio_player0..8 on hoeren.php -> exam parts
HOEREN_NAMES = [
    "Hoeren_Teil1_Beispiel", "Hoeren_Teil1_Text1", "Hoeren_Teil1_Text2",
    "Hoeren_Teil1_Text3", "Hoeren_Teil1_Text4", "Hoeren_Teil1_Text5",
    "Hoeren_Teil2", "Hoeren_Teil3", "Hoeren_Teil4",
]

NOISE = ["Impressum", "Datenschutz", "Cookie", "Copyright", "©", "Nutzungsbedingungen"]

REVEAL_WORDS = ["Teil", "Aufgabe", "Lösung", "Loesung", "Transkript", "Transcript",
                "anzeigen", "einblenden", "mehr", "Text", "Beispiel", "weiter"]


def skill_of(url, title=""):
    hay = (unquote(urlparse(url).path) + " " + urlparse(url).query + " " + title).lower()
    for skill, keys in SKILLS.items():
        if any(k in hay for k in keys):
            return skill
    return None


def clean(text):
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        if len(line) < 60 and any(n.lower() in line.lower() for n in NOISE):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def safe_name(url):
    name = unquote(Path(urlparse(url).path).name) or "file"
    return re.sub(r"[^\w.\-äöüÄÖÜß]", "_", name)


def load(page, url):
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except PWTimeout:
        pass
    for _ in range(5):
        page.mouse.wheel(0, 2500)
        time.sleep(0.3)


def accept_cookies(page):
    for label in ["Alle akzeptieren", "Akzeptieren", "Zustimmen", "Accept", "OK"]:
        try:
            b = page.get_by_role("button", name=re.compile(label, re.I)).first
            if b.is_visible(timeout=1200):
                b.click()
                return
        except Exception:
            pass


def page_links(page):
    try:
        items = page.eval_on_selector_all(
            "a[href]", "els => els.map(e => [e.getAttribute('href'), (e.innerText||'').trim()])")
    except Exception:
        items = []
    out = []
    for href, text in items:
        if not href or href.startswith(("javascript:", "mailto:", "#")):
            continue
        out.append((urljoin(page.url, href.split("#")[0]), text))
    return out


def media_urls(page):
    """Audio sources in <audio>/<source>, plus links to .mp3 and .pdf files."""
    try:
        srcs = page.evaluate("""() => {
            const out = [];
            document.querySelectorAll('audio, audio source, source, [data-src], [data-audio]').forEach(el => {
                for (const a of ['src', 'data-src', 'data-audio']) {
                    const v = el.getAttribute(a);
                    if (v) out.push(v);
                }
            });
            return out;
        }""")
    except Exception:
        srcs = []
    urls = [urljoin(page.url, s) for s in srcs]
    urls += [u for u, _ in page_links(page)]
    # audio paths hidden inside scripts/players (also inside iframes)
    for fr in page.frames:
        try:
            html = fr.content()
        except Exception:
            continue
        for m in re.findall(r"""["'(]([^"'()\s]+?\.(?:mp3|m4a|ogg|wav|pdf))(?:\?[^"'()\s]*)?["')]""", html, re.I):
            urls.append(urljoin(fr.url, m))
    audio = [u for u in urls if re.search(r"\.(mp3|m4a|ogg|wav)(\?|$)", u, re.I)]
    pdfs = [u for u in urls if re.search(r"\.pdf(\?|$)", u, re.I)]
    return list(dict.fromkeys(audio)), list(dict.fromkeys(pdfs))


def jw_audio_tracks(page):
    """Return [(index, url)] for JW Player 'audio_playerN' setups (audio only;
    sign-language 'gebaerden' and lip-reading 'lippen' videos are ignored)."""
    html = page.content()
    out = []
    for m in re.finditer(r"jwplayer\('audio_player(\d+)'\)\.setup\(\{[^}]*?'file'\s*:\s*'([^']+)'", html):
        out.append((int(m.group(1)), urljoin(page.url, m.group(2))))
    return sorted(dict(out).items())


def to_mp3(src, dest):
    try:
        import imageio_ffmpeg, subprocess
        ff = imageio_ffmpeg.get_ffmpeg_exe()
        subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(src), "-vn",
                        "-codec:a", "libmp3lame", "-q:a", "2", str(dest)], check=True)
        return True
    except Exception as e:
        print(f"      mp3 conversion failed ({e}) - keeping the .m4a file")
        return False


def save_hoeren_audio(context, page):
    files = []
    for idx, url in jw_audio_tracks(page):
        name = HOEREN_NAMES[idx] if idx < len(HOEREN_NAMES) else f"Hoeren_Audio{idx}"
        mp3 = AUDIO_DIR / f"{name}.mp3"
        if mp3.exists():
            files.append(mp3.name)
            continue
        try:
            r = context.request.get(url, timeout=180000)
            if not r.ok:
                print(f"      could not download {url} ({r.status})")
                continue
            tmp = AUDIO_DIR / f"{name}.m4a"
            tmp.write_bytes(r.body())
            if to_mp3(tmp, mp3):
                tmp.unlink()
                files.append(mp3.name)
            else:
                files.append(tmp.name)
            print(f"      audio: {files[-1]}")
        except Exception as e:
            print(f"      download failed {url}: {e}")
    return files


def press_play(page):
    """Click play buttons so the player requests its audio files."""
    sel = ("audio, button[aria-label*=play i], button[title*=play i], [title*=abspielen i], "
           "[aria-label*=abspielen i], [class*=play i], button:has-text('Play'), "
           "button:has-text('Abspielen'), a:has-text('Abspielen'), a:has-text('Hörtext')")
    for fr in page.frames:
        try:
            els = fr.locator(sel)
            for i in range(min(els.count(), 30)):
                el = els.nth(i)
                try:
                    tag = el.evaluate("e => e.tagName")
                    if tag == "AUDIO":
                        el.evaluate("e => { e.muted = true; e.play().catch(()=>{}); }")
                    elif el.is_visible(timeout=500):
                        el.click(timeout=1500)
                    page.wait_for_timeout(1200)
                except Exception:
                    continue
        except Exception:
            continue


def dump_html(page, idx):
    DEBUG_DIR.mkdir(parents=True, exist_ok=True)
    for j, fr in enumerate(page.frames):
        try:
            (DEBUG_DIR / f"{idx:02d}_{j}_{safe_name(fr.url or 'frame')}.html").write_text(
                fr.content(), encoding="utf-8")
        except Exception:
            pass


def reveal_and_capture(page):
    sections, seen = [], set()

    def grab(label):
        body = page.query_selector("main") or page.query_selector("body")
        t = clean(body.inner_text()) if body else ""
        if t and hash(t) not in seen:
            seen.add(hash(t))
            sections.append((label, t))

    grab("Seite")
    pat = re.compile("|".join(map(re.escape, REVEAL_WORDS)), re.I)
    cands = page.locator("button, [role=tab], [role=button], summary, a:not([href])")
    for i in range(min(cands.count(), 40)):
        try:
            el = cands.nth(i)
            label = (el.inner_text(timeout=800) or "").strip()
            if not label or len(label) > 40 or not pat.search(label) or not el.is_visible(timeout=800):
                continue
            el.click(timeout=2500)
            time.sleep(1)
            grab(label)
        except Exception:
            continue
    return sections


def download(context, url, dest_dir, saved):
    dest = dest_dir / safe_name(url)
    if url in saved or dest.exists():
        saved.setdefault(url, dest.name)
        return dest.name
    try:
        r = context.request.get(url, timeout=120000)
        if r.ok and len(r.body()) > 1000:
            dest.write_bytes(r.body())
            saved[url] = dest.name
            return dest.name
    except Exception as e:
        print(f"      download failed {url}: {e}")
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default=START_URL)
    ap.add_argument("--show", action="store_true", help="show the browser")
    ap.add_argument("--debug", action="store_true", help="print links found on each page")
    args = ap.parse_args()

    for d in (OUT, AUDIO_DIR, PDF_DIR):
        d.mkdir(parents=True, exist_ok=True)

    results = {s: [] for s in SKILLS}   # skill -> list of (title, url, sections, audio, pdfs)
    other = []
    saved = {}
    sniffed_audio = []                  # audio URLs the page loaded on its own

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.show)
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.on("response", lambda r: sniffed_audio.append(r.url)
                if re.search(r"audio|mpeg", r.headers.get("content-type") or "", re.I) or re.search(r"\.(mp3|m4a|ogg)(\?|$)", r.url, re.I)
                else None)

        start = args.start
        host = urlparse(start).netloc
        queue, seen = deque([(start, None)]), set()
        # also make sure all four skill pages are tried even if not linked
        base = start.rsplit("/", 1)[0] + "/"
        for guess in ["lesen.php", "hoeren.php", "horen.php", "schreiben.php", "sprechen.php"]:
            queue.append((base + guess, None))

        while queue and len(seen) < MAX_PAGES:
            url, parent_skill = queue.popleft()
            url = url.rstrip("?")
            norm = url.rstrip("/")
            if norm in seen:
                continue
            seen.add(norm)
            if urlparse(url).netloc != host or not any(sc in urlparse(url).path for sc in SCOPES):
                continue
            if re.search(r"\.(mp3|pdf|jpg|png|zip)(\?|$)", url, re.I):
                continue
            try:
                sniffed_audio.clear()
                load(page, url)
                if len(seen) == 1:
                    accept_cookies(page)
                if page.url.rstrip("?/") != norm and page.url.rstrip("?/") in seen:
                    continue
                if "404" in page.title():
                    continue
                title = page.title().strip() or url
                skill = skill_of(page.url, title)
                if not skill and "/medien/" in page.url:
                    skill = parent_skill  # e.g. Anzeige texts belong to the page that linked them
                print(f"[{len(seen)}] {skill or '-':9} {title}  <{page.url}>")

                links = page_links(page)
                if args.debug:
                    for u, t in dict.fromkeys(links):
                        print(f"      link: {u}   [{t[:40]}]")

                dump_html(page, len(seen))
                sections = reveal_and_capture(page)
                audio, pdfs = media_urls(page)
                jw_files = save_hoeren_audio(context, page)
                audio = list(dict.fromkeys(audio))
                audio = [u for u in audio if re.search(r"\.mp3(\?|$)", u, re.I)]  # skip .mp4 videos
                a_files = jw_files + [f for f in (download(context, u, AUDIO_DIR, saved) for u in audio) if f]
                p_files = [f for f in (download(context, u, PDF_DIR, saved) for u in pdfs) if f]
                if a_files or p_files:
                    print(f"      saved {len(a_files)} audio, {len(p_files)} pdf")

                entry = (title, page.url, sections, a_files, p_files)
                (results[skill] if skill else other).append(entry)

                for u, _ in links:
                    pu = urlparse(u)
                    u = u.rstrip("?")
                    if pu.netloc == host and any(sc in pu.path for sc in SCOPES) and u.rstrip("/") not in seen:
                        queue.append((u, skill))
                # iframes count as sub-pages too
                for fr in page.frames[1:]:
                    if fr.url and fr.url.startswith("http") and fr.url.rstrip("/") not in seen:
                        queue.append((fr.url, skill))
            except Exception as e:
                print(f"   FAILED {url}: {e}")
            time.sleep(DELAY_SECONDS)

        browser.close()

    # ---- write the 4 files ----
    names = {"Lesen": "Lesen", "Hoeren": "Hören", "Schreiben": "Schreiben", "Sprechen": "Sprechen"}
    for skill, entries in results.items():
        md = [f"# Goethe-Zertifikat B1 – Modellsatz – {names[skill]}\n"]
        if not entries:
            md.append("_No pages found for this skill - run with --debug and check the links._\n")
        for title, url, sections, a_files, p_files in entries:
            md.append(f"## {title}\nSource: {url}\n")
            for label, text in sections:
                md.append(f"### {label}\n\n{text}\n")
            if a_files:
                md.append("### Audio\n\n" + "\n".join(f"- [{f}](audio/{f})" for f in a_files) + "\n")
            if p_files:
                md.append("### PDFs\n\n" + "\n".join(f"- [{f}](pdfs/{f})" for f in p_files) + "\n")
        (OUT / f"{skill}.md").write_text("\n".join(md), encoding="utf-8")
        print(f"{skill}.md: {len(entries)} pages")

    if other:
        md = ["# Other pages (not matched to a skill)\n"]
        for title, url, sections, a_files, p_files in other:
            md.append(f"## {title}\nSource: {url}\n")
            for label, text in sections:
                md.append(f"### {label}\n\n{text}\n")
        (OUT / "_other_pages.md").write_text("\n".join(md), encoding="utf-8")
        print(f"_other_pages.md: {len(other)} pages (check if anything belongs to a skill)")

    (OUT / "README.md").write_text(
        "# Goethe-Zertifikat B1 Modellsatz (private study copy)\n\n"
        "Source: https://bfu.goethe.de/b1_mod/ - © Goethe-Institut. For personal study only; "
        "do not make this repository public.\n\n"
        "- [Lesen](Lesen.md)\n- [Hören](Hoeren.md) - audio in `audio/`\n"
        "- [Schreiben](Schreiben.md)\n- [Sprechen](Sprechen.md)\n", encoding="utf-8")

    print(f"\nDone. Audio files: {len(list(AUDIO_DIR.iterdir()))}, PDFs: {len(list(PDF_DIR.iterdir()))}")
    print(f"Output folder: {OUT.resolve()}")


if __name__ == "__main__":
    main()
