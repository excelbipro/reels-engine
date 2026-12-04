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
CARD_W, CARD_H, CARD_Y = 960, 1420, 130  # media card area; captions live below it
HERE = Path(__file__).resolve().parent
FONTS = HERE / "fonts"
DEFAULT_VOICE = os.environ.get("DEFAULT_VOICE_ID", "pNInz6obpgDQGcFmaJgB")  # ElevenLabs "Adam"
EDGE_VOICE = os.environ.get("EDGE_VOICE", "en-IN-PrabhatNeural")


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


def tts_edge(text, out_mp3):
    import asyncio
    import edge_tts

    async def go():
        words, audio = [], bytearray()
        comm = edge_tts.Communicate(text, EDGE_VOICE, rate="+6%", boundary="WordBoundary")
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
        if len(cur) >= max_words or len(text) >= max_chars or re.search(r"[.,!?;:]$", w[0]):
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    return chunks


def build_ass(words, hook, handle, total, accent, path):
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
Style: Sub,Poppins ExtraBold,78,{accent_c},{white},{ass_color('#0B0B0B','30')},{ass_color('#0B0B0B','30')},0,0,0,0,100,100,0,0,3,20,0,2,70,70,215,1
Style: Hook,Poppins ExtraBold,88,{dark},{dark},{accent_c},{accent_c},0,0,0,0,100,100,0,0,3,26,0,8,90,90,330,1
Style: Handle,Poppins SemiBold,40,{white},{white},{black},{ass_color('#000000','80')},0,0,0,0,100,100,0,0,1,3,1,2,60,60,70,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    hook_end = 3.6
    if hook:
        ev.append(f"Dialogue: 2,{ts(0.15)},{ts(hook_end)},Hook,,0,0,0,,{{\\fad(180,220)}}{esc(hook.upper())}")
    if handle:
        ev.append(f"Dialogue: 1,{ts(0)},{ts(total)},Handle,,0,0,0,,{esc(handle)}")
    chunks = chunk_words(words)
    for i, c in enumerate(chunks):
        start = c[0][1]
        end = chunks[i + 1][0][1] if i + 1 < len(chunks) else min(total, c[-1][2] + 0.6)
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
def compose_filter(src):
    # blurred, darkened fill behind the media so any shape fits 9:16 cleanly
    return (f"[{src}]split[a][b];"
            f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=28:2,eq=brightness=-0.18[bg];"
            f"[b]scale={CARD_W}:{CARD_H}:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:{CARD_Y}+({CARD_H}-h)/2")


def segment_image(img, dur, out, idx):
    frames = max(1, int(round(dur * FPS)))
    zin = idx % 2 == 0  # alternate slow zoom-in / zoom-out
    z = f"min(1.0+0.10*on/{frames},1.10)" if zin else f"max(1.10-0.10*on/{frames},1.0)"
    fc = (compose_filter("0:v") + f",scale={W*2}:{H*2},"
          f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS},"
          f"format=yuv420p[v]")
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", img, "-filter_complex", fc, "-map", "[v]",
         "-frames:v", frames, "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-r", FPS, out])


def segment_video(vid, dur, out, offset):
    fc = compose_filter("0:v") + f",fps={FPS},format=yuv420p[v]"
    run(["ffmpeg", "-y", "-loglevel", "error", "-stream_loop", "-1", "-ss", f"{offset:.2f}", "-i", vid,
         "-filter_complex", fc, "-map", "[v]", "-t", f"{dur:.3f}", "-an",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-r", FPS, out])


# ---------------------------------------------------------------- main
def main():
    raw = Path(sys.argv[1]).read_text() if len(sys.argv) > 1 else os.environ.get("PAYLOAD", "{}")
    p = json.loads(raw)
    name = re.sub(r"[^A-Za-z0-9_-]", "-", p["name"])
    script = p["script"].strip()
    hook = (p.get("hook") or "").strip()
    handle = (p.get("handle") or "").strip()
    accent = p.get("accent") or "#F5B700"
    clips = [c.strip() for c in (p.get("clips") or "").split(",") if c.strip().startswith("http")]
    logo_url = (p.get("logo_url") or "").strip()
    if not clips:
        raise SystemExit("No clips given")

    out_dir = HERE / "out"
    out_dir.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="reel-"))

    # 1. voice
    voice = work / "voice.mp3"
    words, engine = make_voice(script, p.get("voice_id"), voice)
    vdur = probe_duration(voice)
    total = round(vdur + 0.7, 2)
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

    # 3. one segment per clip slot, equal length
    n = len(media)
    seg = total / n
    seg_files = []
    for i, (path, vid) in enumerate(media):
        out = work / f"seg{i:02d}.mp4"
        if vid:
            d = probe_duration(path)
            offset = (i * seg) % max(d - seg, 1) if d > seg else 0
            segment_video(path, seg, out, offset)
        else:
            segment_image(path, seg, out, i)
        seg_files.append(out)
    lst = work / "list.txt"
    lst.write_text("".join(f"file '{f}'\n" for f in seg_files))
    base = work / "base.mp4"
    run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", base])

    # 4. captions + hook + handle
    ass = work / "subs.ass"
    build_ass(words, hook, handle, total, accent, ass)

    # 5. final mix: logo, captions, voice -> Instagram-ready MP4
    inputs = ["-i", base, "-i", voice]
    vf = f"[0:v]ass={ass}:fontsdir={FONTS}[sv]"
    last = "[sv]"
    if logo_url:
        try:
            logo = download(logo_url, work / "logo")
            inputs += ["-i", logo]
            vf += f";[2:v]scale=170:-1,format=rgba[lg];{last}[lg]overlay=60:70[lv]"
            last = "[lv]"
        except Exception as e:
            log("logo skipped:", e)
    final = out_dir / f"{name}.mp4"
    run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", vf + f";{last}format=yuv420p[v]",
         "-map", "[v]", "-map", "1:a", "-t", f"{total:.2f}",
         "-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high", "-b:v", "4500k", "-maxrate", "5000k",
         "-bufsize", "10000k", "-g", str(FPS * 2), "-r", FPS,
         "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart", final])
    log(f"done: {final} ({final.stat().st_size / 1e6:.1f} MB, {probe_duration(final):.1f}s)")
    # small poster image for emails/previews
    run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "1.5", "-i", final, "-frames:v", "1",
         "-vf", "scale=540:-1", out_dir / f"{name}.jpg"])


if __name__ == "__main__":
    main()
