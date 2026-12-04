# Reels Engine

Turns an AI-written script plus brand photos/videos into a 1080×1920 Instagram Reel:
ElevenLabs voiceover, word-by-word captions, hook banner, handle and logo.

**How it runs**
1. Make.com sends a `repository_dispatch` event (`render`) with the script and media links.
2. GitHub Actions runs `render.py` (FFmpeg) and publishes the MP4 to the `videos` branch.
3. GitHub Pages serves it at `https://excelbipro.github.io/reels-engine/v/<name>.mp4`,
   which Make emails for approval and Instagram fetches on publish.

**Settings**
- Secret `ELEVENLABS_API_KEY`: ElevenLabs key (falls back to a free Edge voice if missing).
- Variable `VOICE_ID` (optional): ElevenLabs voice to use.

Fonts: Poppins (SIL Open Font License, see `fonts/OFL.txt`).
