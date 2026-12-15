#!/usr/bin/env python3
"""Gör om morgonrapporter i inbox/ till MP3 med Azure TTS och bygger ett RSS-flöde.

Användning: build_podcast.py <inbox-katalog> <site-katalog>
Miljövariabler: AZURE_SPEECH_KEY, AZURE_SPEECH_REGION, SITE_URL, [VOICE, KEEP_DAYS]
"""
import datetime as dt
import email.utils
import hashlib
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from html import unescape
from pathlib import Path
from xml.sax.saxutils import escape

VOICE = os.environ.get("VOICE", "sv-SE-SofieNeural")
KEEP_DAYS = int(os.environ.get("KEEP_DAYS", "7"))
FORMAT = "audio-24khz-48kbitrate-mono-mp3"
BITRATE = 48000
MAX_CHUNK = 2500  # tecken per anrop, gott om marginal under Azures 10-minutersgräns

VECKODAGAR = ["måndag", "tisdag", "onsdag", "torsdag", "fredag", "lördag", "söndag"]
MANADER = ["januari", "februari", "mars", "april", "maj", "juni", "juli",
           "augusti", "september", "oktober", "november", "december"]


def log(msg):
    print(msg, flush=True)


def clean_text(raw):
    """Tar bort markdown så att inget konstigt läses upp. Returnerar stycken."""
    paras = []
    for block in re.split(r"\n\s*\n", raw.strip()):
        t = block.strip()
        t = re.sub(r"^#+\s*", "", t, flags=re.M)
        t = re.sub(r"\*\*|__|\*|`", "", t)
        t = re.sub(r"^\s*[-•]\s+", "", t, flags=re.M)
        t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
        t = re.sub(r"https?://\S+", "", t)
        t = re.sub(r"\s+", " ", t).strip()
        if t:
            paras.append(t)
    return paras


def chunks(paras):
    cur, size = [], 0
    for p in paras:
        if cur and size + len(p) > MAX_CHUNK:
            yield cur
            cur, size = [], 0
        cur.append(p)
        size += len(p)
    if cur:
        yield cur


# Svenska böjningsändelser som får följa ett lexikonord ("Ciscos", "patchar", "exploiten").
SUFFIX = r"(?:s|en|ens|et|ets|er|erna|ar|arna|ad|ade|ades|at|n)?(?!\w)"


def load_lexicon(path=Path(__file__).with_name("uttal.tsv")):
    """Läser uttalslexikonet. Ord skrivna med gemener matchar oavsett versaler,
    ord med versaler (CISA, SANS) bara exakt som de är skrivna."""
    lex = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.lstrip().startswith("#") or "\t" not in line:
                continue
            word, alias = (x.strip() for x in line.split("\t", 1))
            if word and alias:
                lex[word] = alias
    if not lex:
        return None, {}
    alts = []
    for w in sorted(lex, key=len, reverse=True):
        e = re.escape(w)
        alts.append(f"(?i:{e})" if w == w.lower() else e)
    pattern = re.compile(r"(?<![\w-])(" + "|".join(alts) + ")" + "(?=" + SUFFIX + ")")
    return pattern, lex


LEX_RE, LEXICON = load_lexicon()
LEXICON_LOWER = {k.lower(): v for k, v in LEXICON.items() if k == k.lower()}


def to_ssml(text):
    """Escapar texten och lägger <sub alias> runt engelska ord så att den svenska rösten uttalar dem rätt."""
    if not LEX_RE:
        return escape(text)
    out, pos = [], 0
    for m in LEX_RE.finditer(text):
        word = m.group(1)
        alias = LEXICON.get(word) or LEXICON_LOWER.get(word.lower())
        out.append(escape(text[pos:m.start()]))
        out.append(f'<sub alias="{escape(alias, {chr(34): "&quot;"})}">{escape(word)}</sub>')
        pos = m.end()
    out.append(escape(text[pos:]))
    return "".join(out)


def synth(paras, key, region):
    body = '<break time="700ms"/>'.join(to_ssml(p) for p in paras)
    ssml = (
        '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="sv-SE">'
        f'<voice name="{VOICE}">{body}</voice></speak>'
    ).encode("utf-8")
    url = f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1"
    for attempt in range(5):
        req = urllib.request.Request(url, data=ssml, method="POST", headers={
            "Ocp-Apim-Subscription-Key": key,
            "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": FORMAT,
            "User-Agent": "morgonrapport-podd",
        })
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode("utf-8", "replace")
            log(f"Azure svarade {e.code} (försök {attempt + 1}): {detail}")
            if e.code in (429, 500, 502, 503, 504):
                time.sleep(15 * (attempt + 1))
                continue
            raise SystemExit(1)
        except urllib.error.URLError as e:
            log(f"Nätverksfel mot Azure (försök {attempt + 1}): {e}")
            time.sleep(10)
    raise SystemExit("Gav upp mot Azure efter flera försök")


def title_for(date):
    return f"Morgonrapport {VECKODAGAR[date.weekday()]} {date.day} {MANADER[date.month - 1]}"


def build_feed(site_url, episodes):
    now = email.utils.format_datetime(dt.datetime.now(dt.timezone.utc))
    items = []
    for ep in sorted(episodes, key=lambda e: e["date"], reverse=True):
        d = dt.date.fromisoformat(ep["date"])
        pub = dt.datetime(d.year, d.month, d.day, 5, 45, tzinfo=dt.timezone.utc)
        secs = int(ep["duration"])
        items.append(f"""    <item>
      <title>{escape(title_for(d))}</title>
      <description>{escape(ep["summary"])}</description>
      <content:encoded><![CDATA[{ep["html"]}]]></content:encoded>
      <enclosure url="{site_url}/episodes/{ep["file"]}" length="{ep["bytes"]}" type="audio/mpeg"/>
      <guid isPermaLink="false">morgonrapport-{ep["date"]}-{ep["hash"][:8]}</guid>
      <pubDate>{email.utils.format_datetime(pub)}</pubDate>
      <itunes:duration>{secs // 60}:{secs % 60:02d}</itunes:duration>
      <itunes:explicit>false</itunes:explicit>
    </item>""")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:content="http://purl.org/rss/1.0/modules/content/">
  <channel>
    <title>Morgonrapport</title>
    <link>{site_url}/</link>
    <language>sv-se</language>
    <description>Petters privata morgonrapport: lokalt, Sverige, världen och nätverkssäkerhet.</description>
    <itunes:author>Morgonrapport</itunes:author>
    <itunes:image href="{site_url}/cover.png"/>
    <itunes:category text="News"/>
    <itunes:explicit>false</itunes:explicit>
    <itunes:block>Yes</itunes:block>
    <lastBuildDate>{now}</lastBuildDate>
{chr(10).join(items)}
  </channel>
</rss>
"""


def write_texts(site, episodes, fresh):
    """Sparar rapporttexterna på gh-pages så att nästa morgonrapport kan se vad som redan
    sagts: rapporter/ÅÅÅÅ-MM-DD.md per avsnitt och senaste.md med den senaste."""
    tdir = site / "rapporter"
    tdir.mkdir(exist_ok=True)
    for f in tdir.glob("*.md"):
        if f.stem not in episodes:
            f.unlink()
    for d, ep in episodes.items():
        f = tdir / f"{d}.md"
        if d in fresh:
            f.write_text(fresh[d], encoding="utf-8")
        elif not f.exists():  # äldre avsnitt: återskapa texten ur flödets html
            paras = re.findall(r"<p>(.*?)</p>", ep.get("html", ""), flags=re.S)
            f.write_text("\n\n".join(unescape(p) for p in paras) + "\n", encoding="utf-8")
    if episodes:
        latest = max(episodes)
        text = (tdir / f"{latest}.md").read_text(encoding="utf-8")
        (site / "senaste.md").write_text(f"<!-- Morgonrapport {latest} -->\n{text}", encoding="utf-8")


def main():
    inbox, site = Path(sys.argv[1]), Path(sys.argv[2])
    site_url = os.environ["SITE_URL"].rstrip("/")
    (site / "episodes").mkdir(parents=True, exist_ok=True)
    cover = inbox.parent / "assets" / "cover.png"
    if cover.exists():
        shutil.copy(cover, site / "cover.png")
    db_path = site / "episodes.json"
    episodes = {e["date"]: e for e in json.loads(db_path.read_text())} if db_path.exists() else {}
    cutoff = dt.date.today() - dt.timedelta(days=KEEP_DAYS)

    todo = []
    for f in sorted(inbox.glob("*.*")):
        m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})\.(md|txt)", f.name)
        if not m:
            continue
        date = dt.date.fromisoformat(m.group(1))
        if date < cutoff:
            continue
        raw = f.read_text(encoding="utf-8")
        h = hashlib.sha256(raw.encode()).hexdigest()
        if episodes.get(m.group(1), {}).get("hash") == h:
            continue
        todo.append((date, raw, h))

    if todo:
        key, region = os.environ.get("AZURE_SPEECH_KEY"), os.environ.get("AZURE_SPEECH_REGION")
        if not key or not region:
            raise SystemExit("Saknar hemligheten AZURE_SPEECH_KEY eller AZURE_SPEECH_REGION i repot")

    for date, raw, h in todo:
        paras = clean_text(raw)
        log(f"{date}: {len(paras)} stycken, {sum(map(len, paras))} tecken")
        audio = b"".join(synth(c, key, region.strip()) for c in chunks(paras))
        name = f"{date.isoformat()}-{h[:8]}.mp3"
        old = episodes.get(date.isoformat())
        if old and (site / "episodes" / old["file"]).exists():
            (site / "episodes" / old["file"]).unlink()
        (site / "episodes" / name).write_bytes(audio)
        episodes[date.isoformat()] = {
            "date": date.isoformat(), "file": name, "hash": h, "bytes": len(audio),
            "duration": len(audio) * 8 / BITRATE,
            "summary": " ".join(paras)[:400],
            "html": "".join(f"<p>{escape(p)}</p>" for p in paras),
        }
        log(f"{date}: klart, {len(audio) // 1024} kB, ca {len(audio) * 8 // BITRATE // 60} min")

    for d in [d for d in episodes if dt.date.fromisoformat(d) < cutoff]:
        f = site / "episodes" / episodes.pop(d)["file"]
        if f.exists():
            f.unlink()
        log(f"Rensade bort {d}")

    write_texts(site, episodes, {d.isoformat(): raw for d, raw, _ in todo})

    db_path.write_text(json.dumps(list(episodes.values()), ensure_ascii=False, indent=1))
    (site / "feed.xml").write_text(build_feed(site_url, episodes.values()), encoding="utf-8")
    log(f"Flödet har {len(episodes)} avsnitt: {site_url}/feed.xml")


if __name__ == "__main__":
    main()
