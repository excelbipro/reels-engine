#!/usr/bin/env python3
"""
Reels Engine - turns a script + photos/videos into a 1080x1920 Instagram Reel.

Input: a JSON payload (env PAYLOAD, or a file path as the first argument) with:
  name       output file name without extension (e.g. "<draft-key>-r1")   [required]
  script     voiceover text                                               [required]
  hook       big opening text shown for the first ~3.5 seconds
  handle     Instagram handle shown at the bottom, e.g. "@rankpotential"
  clips      comma-separated list of photo/video URLs (Google Drive links are fine)
  logo_url   optional logo image URL (shown top-left)
  accent     optional brand colour, hex like "#E8B04A"
  voice_id   optional ElevenLabs voice id

Voice: ElevenLabs (env ELEVENLABS_API_KEY). If that fails, falls back to a free
Microsoft Edge voice (en-IN) so a reel is still produced.

Output: out/<name>.mp4  (H.264 + AAC 48 kHz, faststart: Instagram-ready)
"""
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import requests

W, H, FPS = 1080, 1920, 30
CARD_W, CARD_H, CARD_Y = 940, 1340, 120  # media card area; captions live below it
HERE = Path(__file__).resolve().parent
FONTS = HERE / "fonts"
DEFAULT_VOICE = os.environ.get("DEFAULT_VOICE_ID", "pNInz6obpgDQGcFmaJgB")  # ElevenLabs "Adam"
EDGE_VOICE = os.environ.get("EDGE_VOICE", "en-IN-PrabhatNeural")
END_CARD = 3.8  # seconds of branded end card after the voiceover
BRANDS = json.loads((HERE / "brands.json").read_text()) if (HERE / "brands.json").exists() else {}


def log(*a):
    print("[reels]", *a, flush=True)


def run(cmd):
    log(" ".join(str(c) for c in cmd)[:300])
    subprocess.run([str(c) for c in cmd], check=True)


def probe_duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True).stdout.strip()
    try:
        return float(out)
    except ValueError:
        return 0.0


def is_video(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=codec_name", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True).stdout.strip()
    return out not in ("", "mjpeg", "png", "webp", "gif", "bmp", "tiff") and probe_duration(path) > 1.0


# ---------------------------------------------------------------- downloads
def direct_url(url):
    m = re.search(r"(?:id=|/d/)([A-Za-z0-9_-]{20,})", url)
    if "drive.google.com" in url and m:
        return f"https://drive.usercontent.google.com/download?id={m.group(1)}&export=download&confirm=t"
    return url


def download(url, dest):
    r = requests.get(direct_url(url), timeout=180, stream=True, allow_redirects=True,
                     headers={"User-Agent": "Mozilla/5.0 reels-engine"})
    r.raise_for_status()
    if "text/html" in r.headers.get("content-type", ""):
        raise RuntimeError(f"Got a web page instead of a file for {url} (is it shared 'Anyone with the link'?)")
    with open(dest, "wb") as f:
        for chunk in r.iter_content(1 << 20):
            f.write(chunk)
    return dest


# ---------------------------------------------------------------- voice
def tts_elevenlabs(text, voice_id, key, out_mp3):
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/with-timestamps"
    r = requests.post(url, timeout=180, headers={"xi-api-key": key}, json={
        "text": text,
        "model_id": "eleven_multilingual_v2",
        "voice_settings": {"stability": 0.45, "similarity_boost": 0.8, "style": 0.25, "use_speaker_boost": True},
    })
    if r.status_code != 200:
        raise RuntimeError(f"ElevenLabs {r.status_code}: {r.text[:300]}")
    data = r.json()
    Path(out_mp3).write_bytes(base64.b64decode(data["audio_base64"]))
    al = data.get("alignment") or data.get("normalized_alignment")
    chars, starts, ends = al["characters"], al["character_start_times_seconds"], al["character_end_times_seconds"]
    words, cur, ws, we = [], "", None, None
    for c, s, e in zip(chars, starts, ends):
        if c.isspace():
            if cur:
                words.append((cur, ws, we))
            cur, ws, we = "", None, None
        else:
            if not cur:
                ws = s
            cur += c
            we = e
    if cur:
        words.append((cur, ws, we))
    return words


def tts_edge(text, out_mp3, edge_voice=None):
    import asyncio
    import edge_tts

    async def go():
        words, audio = [], bytearray()
        comm = edge_tts.Communicate(text, edge_voice or EDGE_VOICE, rate="+6%", boundary="WordBoundary")
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                audio.extend(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                s = chunk["offset"] / 1e7
                words.append((chunk["text"], s, s + chunk["duration"] / 1e7))
        Path(out_mp3).write_bytes(bytes(audio))
        return words
    return asyncio.run(go())


def tts_mock(text, out_mp3):
    """Silent audio with even word timings - only for offline testing."""
    toks = text.split()
    words, t = [], 0.3
    for w in toks:
        d = 0.18 + 0.045 * len(w)
        words.append((w, t, t + d))
        t += d + 0.05
    run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
         "-t", f"{t + 0.3:.2f}", "-c:a", "libmp3lame", out_mp3])
    return words


DEVANAGARI = re.compile(r"[\u0900-\u097F]")
# second voice for two-person scripts (ElevenLabs "Brian"); Hindi fallbacks for the free voice
DEFAULT_VOICE_2 = os.environ.get("DEFAULT_VOICE_ID_2", "nPczCjzI2devNBz1zQrb")
EDGE_HI = ["hi-IN-MadhurNeural", "hi-IN-SwaraNeural"]
EDGE_EN = ["en-IN-PrabhatNeural", "en-IN-NeerjaNeural"]


def parse_dialogue(script):
    """'Name: line' lines -> [(speaker, text)]. Lines in [brackets] are stage notes and are not spoken."""
    lines = []
    for raw in script.splitlines():
        t = raw.strip()
        if not t or (t.startswith("[") and t.endswith("]")):
            continue
        m = re.match(r"^([^:：]{1,25})[:：]\s*(.+)$", t)
        if not m:
            return None
        lines.append((m.group(1).strip(), m.group(2).strip()))
    speakers = []
    for sp, _ in lines:
        if sp not in speakers:
            speakers.append(sp)
    return lines if len(lines) >= 2 and 2 <= len(speakers) <= 3 else None


SLIDE_TAG = r"#\s*(\d{1,2}(?:\s*[-,]\s*\d{1,2})*)\s*[:：]"


SLIDE_TAG_NC = r"#\s*\d{1,2}(?:\s*[-,]\s*\d{1,2})*\s*[:：]"


def _imgs(tag):
    out = []
    for part in tag.split(","):
        part = part.strip()
        if "-" in part:
            a, b = [int(x) for x in part.split("-")]
            out += list(range(a, b + 1))
        else:
            out.append(int(part))
    return out


def parse_slides(script):
    """Slide mode. Each voice line starts with the image number(s) it shows:
    '#1: ...', '#5-7: ...' (images 5,6,7 share the line), '#31,32: ...'.
    Lines may also be on one line. Returns [(image_numbers, text), ...] or None."""
    text = script.strip()
    if not re.match(r"^" + SLIDE_TAG, text):
        return None
    rows = [(_imgs(tag), t.strip()) for tag, t in
            re.findall(SLIDE_TAG + r"\s*(.*?)(?=\s*" + SLIDE_TAG_NC + r"|$)", text, re.S)]
    rows = [r for r in rows if r[1]]
    return rows if len(rows) >= 2 else None


WAIT_RE = re.compile(r"\[wait\s+(\d+(?:\.\d+)?)\]", re.I)


def make_dialogue_voice(lines, voices, out_mp3, work, single_voice=None, durs=None, waits=None, speed=1.0):
    speakers = []
    for sp, _ in lines:
        if sp not in speakers:
            speakers.append(sp)
    hindi = any(DEVANAGARI.search(t) for _, t in lines)
    edge_list = EDGE_HI if hindi else EDGE_EN
    defaults = [voices.get(sp) for sp in speakers]
    el_ids = [d or [DEFAULT_VOICE_2, DEFAULT_VOICE, DEFAULT_VOICE_2][i] for i, d in enumerate(defaults)]
    if single_voice:
        el_ids = [single_voice] * len(speakers)
    key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    mock = os.environ.get("MOCK_TTS") == "1"
    gap = 0.35
    words, parts, t0, engine = [], [], 0.0, None
    for n, (sp, text) in enumerate(lines):
        idx = speakers.index(sp)
        extra = sum(float(x) for x in WAIT_RE.findall(text))
        text = WAIT_RE.sub("", text).strip()
        part = work / f"line{n}.mp3"
        w = None
        if mock:
            w, engine = tts_mock(text, part), "mock"
        elif key and engine != "edge":
            try:
                w, engine = tts_elevenlabs(text, el_ids[idx], key, part), "elevenlabs"
            except Exception as e:
                log("ElevenLabs failed, using free Edge voices:", e)
        if w is None:
            w, engine = tts_edge(text, part, edge_list[idx % len(edge_list)]), "edge"
        wav = work / f"line{n}.wav"
        run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(part), "-af", (f"atempo={speed}," if speed != 1.0 else "") + f"apad=pad_dur={gap + extra}",
             "-ar", "48000", "-ac", "2", str(wav)])
        words += [(x, a / speed + t0, b / speed + t0) for x, a, b in w]
        parts.append(wav)
        d = probe_duration(wav)
        if extra and waits is not None:
            waits.append((t0 + d - gap - extra, t0 + d - gap))
        if durs is not None:
            durs.append(d)
        t0 += d
    lst = work / "lines.txt"
    lst.write_text("".join(f"file '{p}'\n" for p in parts))
    run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
         "-c:a", "libmp3lame", "-b:a", "192k", str(out_mp3)])
    return words, engine + ("-slides" if single_voice else "-dialogue")


def make_voice(text, voice_id, out_mp3):
    if os.environ.get("MOCK_TTS") == "1":
        return tts_mock(text, out_mp3), "mock"
    key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if key:
        try:
            return tts_elevenlabs(text, voice_id or DEFAULT_VOICE, key, out_mp3), "elevenlabs"
        except Exception as e:  # keep going with the free voice
            log("ElevenLabs failed, using free Edge voice:", e)
    return tts_edge(text, out_mp3), "edge"


# ---------------------------------------------------------------- subtitles (ASS)
def ass_color(hex_rgb, alpha="00"):
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha}{b}{g}{r}".upper()


def ts(t):
    t = max(0.0, t)
    hh, rem = divmod(t, 3600)
    mm, ss = divmod(rem, 60)
    return f"{int(hh)}:{int(mm):02d}:{ss:05.2f}"


def esc(s):
    return s.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def chunk_words(words, max_words=3, max_chars=18):
    chunks, cur = [], []
    for w in words:
        cur.append(w)
        text = " ".join(x[0] for x in cur)
        if len(cur) >= max_words or len(text) >= max_chars or re.search(r"[.,!?;:।]$", w[0]):
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    return chunks


def build_ass(words, hook, handle, total, accent, path, strip="", voice_end=None):
    accent_c = ass_color(accent)
    white, black = ass_color("#FFFFFF"), ass_color("#000000")
    dark = ass_color("#111111")
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,Poppins ExtraBold,78,{accent_c},{white},{ass_color('#0B0B0B','30')},{ass_color('#0B0B0B','30')},0,0,0,0,100,100,0,0,3,20,0,2,70,70,285,1\nStyle: Strip,Poppins SemiBold,44,{dark},{dark},{accent_c},{accent_c},0,0,0,0,100,100,0,0,3,14,0,2,60,60,150,1
Style: Hook,Poppins ExtraBold,88,{dark},{dark},{accent_c},{accent_c},0,0,0,0,100,100,0,0,3,26,0,8,90,90,330,1
Style: Handle,Poppins SemiBold,40,{white},{white},{black},{ass_color('#000000','80')},0,0,0,0,100,100,0,0,1,3,1,2,60,60,70,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    hook_end = 3.6
    if hook:
        ev.append(f"Dialogue: 2,{ts(0.15)},{ts(hook_end)},Hook,,0,0,0,,{{\\fad(180,220)}}{esc(hook.upper())}")
    voice_end = voice_end or total
    if handle:
        ev.append(f"Dialogue: 1,{ts(0)},{ts(voice_end)},Handle,,0,0,0,,{esc(handle)}")
    if strip:
        ev.append(f"Dialogue: 1,{ts(0)},{ts(voice_end)},Strip,,0,0,0,,{esc(strip)}")
    chunks = chunk_words(words)
    for i, c in enumerate(chunks):
        start = c[0][1]
        end = chunks[i + 1][0][1] if i + 1 < len(chunks) else min(voice_end, c[-1][2] + 0.6)
        if start < hook_end - 0.2:  # keep the hook screen clean; captions start after it
            if end <= hook_end:
                continue
            start = hook_end
        parts = []
        for w, ws, we in c:
            k = max(1, int(round((we - ws) * 100)))
            parts.append(f"{{\\k{k}}}{esc(w.upper())}")
        ev.append(f"Dialogue: 0,{ts(start)},{ts(end)},Sub,,0,0,0,,{{\\fad(60,0)}}{' '.join(parts)}")
    Path(path).write_text(head + "\n".join(ev) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- visuals
def compose_filter(src, full=False):
    if full:  # already a 9:16 design: use the whole screen
        return f"[{src}]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"
    # blurred, darkened fill behind the media so any shape fits 9:16 cleanly
    return (f"[{src}]split[a][b];"
            f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=28:2,eq=brightness=-0.18[bg];"
            f"[b]scale={CARD_W}:{CARD_H}:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:{CARD_Y}+({CARD_H}-h)/2")


def segment_image(img, dur, out, idx, zoom=0.10):
    frames = max(1, int(round(dur * FPS)))
    zin = idx % 2 == 0  # alternate slow zoom-in / zoom-out
    z = (f"min(1.0+{zoom}*on/{frames},{1 + zoom})" if zin
         else f"max({1 + zoom}-{zoom}*on/{frames},1.0)")
    full = False
    try:
        from PIL import Image
        iw, ih = Image.open(img).size
        full = abs(ih / iw - H / W) < 0.06
    except Exception:
        pass
    fc = (compose_filter("0:v", full) + f",scale={W*2}:{H*2},"
          f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS},"
          f"format=yuv420p[v]")
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", img, "-filter_complex", fc, "-map", "[v]",
         "-frames:v", frames, "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-r", FPS, out])


def segment_video(vid, dur, out, offset):
    fc = compose_filter("0:v") + f",fps={FPS},format=yuv420p[v]"
    run(["ffmpeg", "-y", "-loglevel", "error", "-stream_loop", "-1", "-ss", f"{offset:.2f}", "-i", vid,
         "-filter_complex", fc, "-map", "[v]", "-t", f"{dur:.3f}", "-an",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-r", FPS, out])


# ---------------------------------------------------------------- end card
def hex_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def make_end_card(cfg, brand, accent, logo_path, out_png):
    from PIL import Image, ImageDraw, ImageFont, ImageFilter
    bg = hex_rgb(cfg.get("bg", "#111111"))
    img = Image.new("RGB", (W, H), bg)
    # soft accent glow
    glow = Image.new("RGB", (W, H), (0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((W * 0.1, H * 0.25, W * 0.9, H * 0.6), fill=hex_rgb(accent))
    glow = glow.filter(ImageFilter.GaussianBlur(220))
    img = Image.blend(img, Image.composite(glow, img, glow.convert("L")), 0.35)
    d = ImageDraw.Draw(img)
    xb = str(FONTS / "Poppins-ExtraBold.ttf")
    sb = str(FONTS / "Poppins-SemiBold.ttf")

    def center_text(y, text, font, fill):
        w = d.textlength(text, font=font)
        d.text(((W - w) / 2, y), text, font=font, fill=fill)

    y = 560
    if logo_path:
        try:
            lg = Image.open(logo_path).convert("RGBA")
            lg.thumbnail((420, 300), Image.LANCZOS)
            img.paste(lg, ((W - lg.width) // 2, y - lg.height - 40), lg)
        except Exception as e:
            log("end-card logo skipped:", e)
    # wordmark in brand colours, auto-sized to fit
    parts = cfg.get("wordmark") or [[brand, "#FFFFFF"]]
    size = 150
    while size > 60:
        f = ImageFont.truetype(xb, size)
        if sum(d.textlength(t, font=f) for t, _ in parts) <= W - 140:
            break
        size -= 6
    total_w = sum(d.textlength(t, font=f) for t, _ in parts)
    x = (W - total_w) / 2
    for t, col in parts:
        d.text((x, y), t, font=f, fill=hex_rgb(col))
        x += d.textlength(t, font=f)
    y += size + 50
    if cfg.get("tagline"):
        center_text(y, cfg["tagline"], ImageFont.truetype(sb, 38), (215, 220, 230))
        y += 120
    # call-to-action button
    cta = cfg.get("end_cta", "")
    if cta:
        fc = ImageFont.truetype(xb, 54)
        tw = d.textlength(cta, font=fc)
        bw, bh = tw + 110, 130
        bx, by = (W - bw) / 2, y
        d.rounded_rectangle((bx, by, bx + bw, by + bh), radius=65, fill=hex_rgb(accent))
        d.text((bx + 55, by + 30), cta, font=fc, fill=(17, 17, 17))
        y += bh + 60
    if cfg.get("end_sub"):
        center_text(y, cfg["end_sub"], ImageFont.truetype(sb, 40), (255, 255, 255))
    img.save(out_png)
    return out_png


def segment_fullframe(img, dur, out):
    frames = max(1, int(round(dur * FPS)))
    fc = (f"[0:v]scale={W*2}:{H*2},zoompan=z='min(1.0+0.04*on/{frames},1.04)':x='iw/2-(iw/zoom/2)':"
          f"y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS},fade=t=in:st=0:d=0.35,format=yuv420p[v]")
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", img, "-filter_complex", fc, "-map", "[v]",
         "-frames:v", frames, "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-r", FPS, out])


# ---------------------------------------------------------------- main
def main():
    raw = Path(sys.argv[1]).read_text() if len(sys.argv) > 1 else os.environ.get("PAYLOAD", "{}")
    p = json.loads(raw)
    if isinstance(p.get("opts"), dict):  # extra settings packed together (GitHub allows max 10 fields)
        p.update(p.pop("opts"))
    name = re.sub(r"[^A-Za-z0-9_-]", "-", p["name"])
    script = p["script"].strip()
    hook = (p.get("hook") or "").strip()
    handle = (p.get("handle") or "").strip()
    brand = (p.get("brand") or "").strip()
    cfg = BRANDS.get(brand, {})
    accent = cfg.get("accent") or p.get("accent") or "#F5B700"
    clips = [c.strip() for c in (p.get("clips") or "").split(",") if c.strip().startswith("http")]
    logo_url = (p.get("logo_url") or "").strip()
    if not clips:
        raise SystemExit("No clips given")

    out_dir = HERE / "out"
    out_dir.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="reel-"))

    # 1. voice
    voice = work / "voice.mp3"
    slides = parse_slides(script)
    line_durs = []
    dialogue = None if slides else parse_dialogue(script)
    waits = []
    if slides:
        if not p.get("keep_hook"):
            hook = ""  # the slide's own headline is the hook; don't cover it
        words, engine = make_dialogue_voice([("N", t) for _, t in slides], {}, voice, work,
                                            single_voice=p.get("voice_id") or DEFAULT_VOICE,
                                            durs=line_durs, waits=waits,
                                            speed=float(p.get("speed") or 1.0))
    elif dialogue:
        words, engine = make_dialogue_voice(dialogue, p.get("voices") or {}, voice, work)
    else:
        words, engine = make_voice(script, p.get("voice_id"), voice)
    vdur = probe_duration(voice)
    voice_end = round(vdur + 0.4, 2)
    total = round(voice_end + END_CARD, 2)
    log(f"voice={engine} duration={vdur:.1f}s words={len(words)}")

    # 2. media (download each distinct URL once)
    cache, media = {}, []
    for i, url in enumerate(clips):
        if url not in cache:
            dest = work / f"m{len(cache)}"
            try:
                download(url, dest)
                cache[url] = (dest, is_video(dest))
            except Exception as e:
                log("skipping media:", url, e)
                cache[url] = None
        if cache[url]:
            media.append(cache[url])
    if not media:
        raise SystemExit("None of the photos/videos could be downloaded")

    # 3. segments: slide mode = one image per voice line (in order); otherwise equal slots
    if slides:
        plan = []
        for (nums, _), d in zip(slides, line_durs):
            nums = [k for k in nums if 1 <= k <= len(media)] or [min(len(plan) + 1, len(media))]
            plan += [(media[k - 1], d / len(nums)) for k in nums]
        plan[-1] = (plan[-1][0], plan[-1][1] + (voice_end - sum(line_durs)))
    else:
        plan = [(m, voice_end / len(media)) for m in media]
    seg_files = []
    for i, ((path, vid), seg) in enumerate(plan):
        out = work / f"seg{i:02d}.mp4"
        if vid:
            d = probe_duration(path)
            offset = (i * seg) % max(d - seg, 1) if d > seg else 0
            segment_video(path, seg, out, offset)
        else:
            segment_image(path, seg, out, i, zoom=(0.02 if seg < 3 else 0.04) if slides else 0.10)
        seg_files.append(out)
    # branded end card
    logo_path = None
    if logo_url:
        try:
            logo_path = download(logo_url, work / "logo")
        except Exception as e:
            log("logo skipped:", e)
    end_png = make_end_card(cfg, brand or "", accent, logo_path, work / "end.png")
    end_mp4 = work / "end.mp4"
    segment_fullframe(end_png, END_CARD, end_mp4)
    seg_files.append(end_mp4)
    lst = work / "list.txt"
    lst.write_text("".join(f"file '{f}'\n" for f in seg_files))
    base = work / "base.mp4"
    run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", base])

    # 4. captions + hook + handle
    ass = work / "subs.ass"
    build_ass(words, hook, handle, total, accent, ass, strip=cfg.get("strip", ""), voice_end=voice_end)
    if p.get("hook_top"):  # put the hook above the media instead of over it
        lines = open(ass, encoding="utf-8").read().split("\n")
        for k, ln in enumerate(lines):
            if ln.startswith("Dialogue:") and ",Hook," in ln and "\\pos" not in ln:
                f = ln.split(",", 9)
                f[7] = "18"
                lines[k] = ",".join(f)
        open(ass, "w", encoding="utf-8").write("\n".join(lines))
    if slides and p.get("overlays"):  # e.g. a big "ANSWER: B" while a given voice line plays
        starts = [sum(line_durs[:k]) for k in range(len(line_durs))]
        ev = []
        for o in p["overlays"]:
            k = int(o.get("line", 1)) - 1
            if 0 <= k < len(line_durs):
                ev.append(f"Dialogue: 4,{ts(starts[k] + 0.1)},{ts(starts[k] + line_durs[k])},Hook,,0,0,0,,"
                          f"{{\\an5\\pos({W // 2},1500)\\fs72}}{o['text']}")
        with open(ass, "a", encoding="utf-8") as fh:
            fh.write("\n".join(ev) + "\n")
    if waits:
        ev = []
        for a, b in waits:
            n = int(round(b - a))
            for k in range(n):
                ev.append(f"Dialogue: 3,{ts(a + k)},{ts(min(a + k + 1, b))},Hook,,0,0,0,,"
                          f"{{\\an5\\pos({W - 150},{250})\\fs150}}{n - k}")
            ev.append(f"Dialogue: 3,{ts(a)},{ts(b)},Sub,,0,0,0,,{{\\fs64}}COMMENT: A / B / C / D")
        with open(ass, "a", encoding="utf-8") as fh:
            fh.write("\n".join(ev) + "\n")

    # 5. final mix: logo, captions, voice -> Instagram-ready MP4
    inputs = ["-i", base, "-i", voice]
    vf = f"[0:v]ass={ass}:fontsdir={FONTS}[sv]"
    last = "[sv]"
    # logo is shown on the end card (corner logo removed: screenshots often already show it)
    final = out_dir / f"{name}.mp4"
    run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", vf + f";{last}format=yuv420p[v]",
         "-map", "[v]", "-map", "1:a", "-af", "apad", "-t", f"{total:.2f}",
         "-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high", "-b:v", "4500k", "-maxrate", "5000k",
         "-bufsize", "10000k", "-g", str(FPS * 2), "-r", FPS,
         "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart", final])
    log(f"done: {final} ({final.stat().st_size / 1e6:.1f} MB, {probe_duration(final):.1f}s)")
    # small poster image for emails/previews
    run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "1.5", "-i", final, "-frames:v", "1",
         "-vf", "scale=540:-1", out_dir / f"{name}.jpg"])


if __name__ == "__main__":
    main()
