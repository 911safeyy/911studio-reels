#!/usr/bin/env python3
"""
911Studio Reels Renderer (1080x1920, H.264/AAC, zero watermarks).
Visual priority:
  1. Official Steam gameplay trailer (HLS h264 or MP4/WebM)
  2. Real press/article/storefront image with smooth Ken Burns zoom
  3. Optional Pexels vertical gaming B-roll (if PEXELS_API_KEY is set)
  4. Clean branded dark gradient card fallback

Voiceover priority (auto-fallback):
  1. ElevenLabs (eleven_flash_v2_5 -> 0.5 credits/char, doubles free tier!)
  2. Cartesia Sonic (20k free credits/month)
  3. Edge TTS (unlimited free neural voice)

Captions:
  - Word-level timestamps via faster-whisper (base.en, CPU int8)
  - Rendered as bold uppercase ASS subtitles with active-word yellow highlight
"""

import asyncio
import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Optional

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

WORK = Path("work")
WORK.mkdir(parents=True, exist_ok=True)

W, H = 1080, 1920
FPS = 30
FONT_PATH = Path("fonts/Montserrat-ExtraBold.ttf")
BOLD_FONT = str(FONT_PATH) if FONT_PATH.exists() else "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_NAME = os.getenv("FONT_FAMILY", "").strip() or ("Montserrat" if FONT_PATH.exists() else "DejaVu Sans")

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"


def run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    print(f"$ {' '.join(cmd[:8])}{' ...' if len(cmd) > 8 else ''}", flush=True)
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def ffprobe_duration(path: Path) -> float:
    try:
        res = run(
            [
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            ],
            check=True,
        )
        return max(0.0, float(res.stdout.strip()))
    except Exception:
        return 0.0


def ffprobe_has_audio(path: Path) -> bool:
    try:
        res = run(
            [
                "ffprobe", "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=codec_type",
                "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            ],
            check=True,
        )
        return "audio" in res.stdout
    except Exception:
        return False


def ffprobe_has_video(path: Path) -> bool:
    try:
        res = run(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=codec_type",
                "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            ],
            check=True,
        )
        return "video" in res.stdout
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 1. Text-to-Speech (ElevenLabs -> Cartesia -> Edge TTS)
# ---------------------------------------------------------------------------

def tts_elevenlabs(text: str, out_mp3: Path) -> bool:
    api_key = os.getenv("ELEVENLABS_API_KEY", "").strip()
    if not api_key:
        return False
    voice_id = os.getenv("ELEVENLABS_VOICE_ID", "").strip() or "pNInz6obpgDQGcFmaJgB"  # Adam
    # eleven_flash_v2_5 uses ~0.5 credits/char on ElevenLabs, stretching the 10k free tier to ~20k chars!
    for model_id in ["eleven_flash_v2_5", "eleven_turbo_v2_5", "eleven_multilingual_v2"]:
        try:
            payload = {
                "text": text,
                "model_id": model_id,
                "voice_settings": {
                    "stability": 0.48,
                    "similarity_boost": 0.78,
                    "use_speaker_boost": True,
                },
            }
            if model_id == "eleven_multilingual_v2":
                payload["voice_settings"]["style"] = 0.28
            r = requests.post(
                f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
                headers={
                    "xi-api-key": api_key,
                    "Content-Type": "application/json",
                    "Accept": "audio/mpeg",
                },
                json=payload,
                timeout=45,
            )
            if r.status_code == 200 and len(r.content) > 4000:
                out_mp3.write_bytes(r.content)
                if ffprobe_duration(out_mp3) > 1.0:
                    print(f"[TTS] ElevenLabs succeeded ({model_id})", flush=True)
                    return True
            print(f"[TTS] ElevenLabs {model_id} HTTP {r.status_code}: {r.text[:200]}", flush=True)
            if r.status_code in (401, 402, 429):
                break
        except Exception as e:
            print(f"[TTS] ElevenLabs {model_id} error: {e}", flush=True)
    return False


def _pick_cartesia_voice(api_key: str) -> Optional[str]:
    env_voice = os.getenv("CARTESIA_VOICE_ID", "").strip()
    if env_voice:
        return env_voice
    try:
        r = requests.get(
            "https://api.cartesia.ai/voices",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Cartesia-Version": "2026-08-14",
            },
            timeout=20,
        )
        if r.status_code == 200:
            data = r.json()
            voices = data.get("data", data) if isinstance(data, dict) else data
            for v in voices:
                lang = str(v.get("language", "")).lower()
                if lang.startswith("en") and v.get("id"):
                    return v["id"]
            if voices and isinstance(voices[0], dict) and voices[0].get("id"):
                return voices[0]["id"]
    except Exception as e:
        print(f"[TTS] Cartesia list voices error: {e}", flush=True)
    return None


def tts_cartesia(text: str, out_mp3: Path) -> bool:
    api_key = os.getenv("CARTESIA_API_KEY", "").strip()
    if not api_key:
        return False
    voice_id = _pick_cartesia_voice(api_key)
    if not voice_id:
        print("[TTS] Cartesia: no voice ID available", flush=True)
        return False
    wav_path = WORK / "voice_cartesia.wav"
    for model_id in ["sonic-3.6", "sonic-2", "sonic-english"]:
        try:
            r = requests.post(
                "https://api.cartesia.ai/tts/bytes",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Cartesia-Version": "2026-08-14",
                    "Content-Type": "application/json",
                },
                json={
                    "model_id": model_id,
                    "transcript": text,
                    "voice": {"mode": "id", "id": voice_id},
                    "output_format": {
                        "container": "wav",
                        "encoding": "pcm_s16le",
                        "sample_rate": 44100,
                    },
                },
                timeout=45,
            )
            if r.status_code == 200 and len(r.content) > 4000:
                wav_path.write_bytes(r.content)
                run(["ffmpeg", "-y", "-i", str(wav_path), "-ar", "44100", "-ac", "2", "-b:a", "192k", str(out_mp3)])
                if ffprobe_duration(out_mp3) > 1.0:
                    print(f"[TTS] Cartesia succeeded ({model_id})", flush=True)
                    return True
            print(f"[TTS] Cartesia {model_id} HTTP {r.status_code}: {r.text[:200]}", flush=True)
            if r.status_code in (401, 402, 429):
                break
        except Exception as e:
            print(f"[TTS] Cartesia {model_id} error: {e}", flush=True)
    return False


async def _edge_tts_async(text: str, out_mp3: Path, voice: str) -> None:
    import edge_tts
    communicate = edge_tts.Communicate(text, voice=voice, rate="+6%")
    await communicate.save(str(out_mp3))


def tts_edge(text: str, out_mp3: Path) -> bool:
    voice = os.getenv("EDGE_TTS_VOICE", "").strip() or "en-US-ChristopherNeural"
    try:
        asyncio.run(_edge_tts_async(text, out_mp3, voice))
        if out_mp3.exists() and ffprobe_duration(out_mp3) > 1.0:
            print(f"[TTS] Edge TTS succeeded ({voice})", flush=True)
            return True
    except Exception as e:
        print(f"[TTS] Edge TTS error: {e}", flush=True)
    return False


def generate_voiceover(script: str, provider_pref: str, out_mp3: Path) -> str:
    clean = re.sub(r"https?://\S+", "", script).strip()
    order = {
        "elevenlabs": [("ElevenLabs", tts_elevenlabs), ("Cartesia", tts_cartesia), ("Edge TTS", tts_edge)],
        "cartesia": [("Cartesia", tts_cartesia), ("ElevenLabs", tts_elevenlabs), ("Edge TTS", tts_edge)],
        "edge": [("Edge TTS", tts_edge)],
    }.get(provider_pref.lower(), [("ElevenLabs", tts_elevenlabs), ("Cartesia", tts_cartesia), ("Edge TTS", tts_edge)])

    for label, fn in order:
        if fn(clean, out_mp3):
            return label
    raise RuntimeError("All TTS providers failed.")


# ---------------------------------------------------------------------------
# 2. Word-level ASS Captions (faster-whisper + clean fallback)
# ---------------------------------------------------------------------------

def _ass_time(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int(round((sec - int(sec)) * 100))
    if cs >= 100:
        cs = 99
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _esc_ass(word: str) -> str:
    return word.replace("{", "").replace("}", "").replace("\\", "").strip()


def extract_word_timings(audio_path: Path, fallback_script: str, audio_dur: float) -> list[dict]:
    try:
        from faster_whisper import WhisperModel
        model = WhisperModel("base.en", device="cpu", compute_type="int8")
        segments, _ = model.transcribe(str(audio_path), word_timestamps=True, vad_filter=True)
        words = []
        for seg in segments:
            if not seg.words:
                continue
            for w in seg.words:
                tok = _esc_ass(w.word)
                if tok:
                    words.append({"word": tok, "start": float(w.start), "end": float(w.end)})
        if len(words) >= 3:
            print(f"[Captions] Whisper extracted {len(words)} words", flush=True)
            return words
    except Exception as e:
        print(f"[Captions] Whisper failed, using uniform fallback: {e}", flush=True)

    # Uniform timing fallback so rendering never breaks
    toks = [_esc_ass(t) for t in fallback_script.split() if _esc_ass(t)]
    if not toks:
        return []
    step = audio_dur / len(toks)
    return [{"word": t, "start": i * step, "end": (i + 1) * step} for i, t in enumerate(toks)]


def write_ass_captions(words: list[dict], out_ass: Path) -> None:
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Reel,{FONT_NAME},76,&H00FFFFFF,&H0000EAFF,&H00000000,&H99000000,-1,0,0,0,100,100,1,0,1,7,3,2,70,70,415,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    # Group into crisp 3-word phrases (max ~20 chars), breaking at sentence punctuation
    chunks = []
    cur = []
    for w in words:
        cur.append(w)
        chars = sum(len(x["word"]) + 1 for x in cur)
        ends_sent = w["word"][-1:] in ".!?"
        if len(cur) >= 3 or chars >= 20 or ends_sent:
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)

    events = []
    for chunk in chunks:
        for i, active in enumerate(chunk):
            start = active["start"]
            end = chunk[i + 1]["start"] if i + 1 < len(chunk) else max(active["end"], start + 0.18)
            if end <= start:
                end = start + 0.12
            parts = []
            for j, item in enumerate(chunk):
                upper = item["word"].upper()
                if j == i:
                    # Bright gaming yellow highlight + slight pop scale
                    parts.append(r"{\c&H0000EAFF&\fscx108\fscy108}" + upper + r"{\c&H00FFFFFF&\fscx100\fscy100}")
                else:
                    parts.append(upper)
            text = " ".join(parts)
            events.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Reel,,0,0,0,,{text}")

    out_ass.write_text(header + "\n".join(events) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# 3. Real Visual Assets (Steam Trailer -> Article Image -> Pexels -> Card)
# ---------------------------------------------------------------------------

def _normalize_title(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def lookup_steam_appid(game_name: str) -> Optional[str]:
    if not game_name or len(game_name.strip()) < 2:
        return None
    try:
        r = requests.get(
            "https://store.steampowered.com/api/storesearch/",
            params={"term": game_name.strip(), "l": "english", "cc": "us"},
            headers={"User-Agent": UA},
            timeout=15,
        )
        if r.status_code != 200:
            return None
        items = r.json().get("items") or []
        if not items:
            return None
        target = _normalize_title(game_name)
        best = None
        for it in items[:5]:
            name = _normalize_title(it.get("name", ""))
            if name == target:
                return str(it["id"])
            if target in name or name in target:
                if best is None:
                    best = str(it["id"])
        return best
    except Exception as e:
        print(f"[Visual] Steam search error: {e}", flush=True)
        return None


def fetch_steam_trailer(appid: str, duration: float, out_mp4: Path) -> Optional[str]:
    try:
        r = requests.get(
            "https://store.steampowered.com/api/appdetails",
            params={"appids": str(appid), "cc": "us", "l": "english"},
            headers={"User-Agent": UA},
            timeout=20,
        )
        if r.status_code != 200:
            return None
        entry = r.json().get(str(appid)) or {}
        if not entry.get("success"):
            return None
        data = entry.get("data") or {}
        movies = data.get("movies") or []
        if not movies:
            return None

        # Prefer first movie with HLS h264 or direct MP4/WebM
        candidates = []
        for m in movies[:3]:
            if m.get("hls_h264"):
                candidates.append(m["hls_h264"])
            mp4 = m.get("mp4") or {}
            if mp4.get("max"):
                candidates.append(mp4["max"])
            if mp4.get("480"):
                candidates.append(mp4["480"])
            webm = m.get("webm") or {}
            if webm.get("max"):
                candidates.append(webm["max"])

        for url in candidates:
            # Skip first 6s to jump past black publisher logos when clip is long
            for ss in (6, 0):
                try:
                    raw = WORK / "steam_raw.mp4"
                    if raw.exists():
                        raw.unlink()
                    res = run(
                        [
                            "ffmpeg", "-y",
                            "-ss", str(ss),
                            "-i", url,
                            "-t", f"{duration + 1.5:.2f}",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                            "-c:a", "aac", "-b:a", "128k",
                            "-movflags", "+faststart",
                            str(raw),
                        ],
                        check=False,
                    )
                    if res.returncode == 0 and raw.exists() and ffprobe_has_video(raw) and ffprobe_duration(raw) >= max(4.0, duration * 0.5):
                        raw.replace(out_mp4)
                        game_title = data.get("name", f"App {appid}")
                        print(f"[Visual] Steam trailer clipped for {game_title} (ss={ss}s)", flush=True)
                        return f"Steam Trailer ({game_title})"
                except Exception as e:
                    print(f"[Visual] Steam trailer clip attempt failed: {e}", flush=True)
    except Exception as e:
        print(f"[Visual] Steam appdetails error: {e}", flush=True)
    return None


def download_image(url: str, out_img: Path) -> bool:
    if not url or not url.startswith("https://"):
        return False
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=20)
        if r.status_code != 200 or len(r.content) < 2000:
            return False
        out_img.write_bytes(r.content)
        with Image.open(out_img) as im:
            im.convert("RGB").save(out_img, format="JPEG", quality=95)
        print(f"[Visual] Downloaded article image ({out_img.stat().st_size} bytes)", flush=True)
        return True
    except Exception as e:
        print(f"[Visual] Image download failed: {e}", flush=True)
        return False


def fetch_pexels_broll(out_mp4: Path, duration: float) -> Optional[str]:
    key = os.getenv("PEXELS_API_KEY", "").strip()
    if not key:
        return None
    try:
        r = requests.get(
            "https://api.pexels.com/videos/search",
            params={"query": "gaming pc setup neon", "orientation": "portrait", "per_page": 5},
            headers={"Authorization": key},
            timeout=20,
        )
        if r.status_code != 200:
            return None
        for v in (r.json().get("videos") or []):
            files = sorted(
                [f for f in (v.get("video_files") or []) if f.get("file_type") == "video/mp4" and f.get("width", 0) >= 720],
                key=lambda x: abs(x.get("width", 0) - 1080),
            )
            if not files:
                continue
            vr = requests.get(files[0]["link"], timeout=35)
            if vr.status_code == 200 and len(vr.content) > 50000:
                tmp = WORK / "pexels_raw.mp4"
                tmp.write_bytes(vr.content)
                run([
                    "ffmpeg", "-y", "-stream_loop", "-1", "-i", str(tmp),
                    "-t", f"{duration + 1.0:.2f}",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-an",
                    str(out_mp4),
                ])
                if ffprobe_has_video(out_mp4):
                    print("[Visual] Pexels B-roll clip ready", flush=True)
                    return "Pexels Gaming B-Roll"
    except Exception as e:
        print(f"[Visual] Pexels error: {e}", flush=True)
    return None


# ---------------------------------------------------------------------------
# 4. Crisp Branded Top Overlay (Pillow PNG) + FFmpeg Final Composite
# ---------------------------------------------------------------------------

def _load_font(size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(BOLD_FONT, size)
    except Exception:
        return ImageFont.load_default()


def build_overlay_png(hook_badge: str, headline: str, out_png: Path) -> None:
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Top and bottom subtle dark gradients so badge/headline & captions always pop
    for y in range(520):
        alpha = int(195 * (1 - y / 520) ** 1.4)
        draw.line([(0, y), (W, y)], fill=(8, 10, 18, alpha))
    for y in range(H - 640, H):
        prog = (y - (H - 640)) / 640
        alpha = int(205 * (prog ** 1.3))
        draw.line([(0, y), (W, y)], fill=(8, 10, 18, alpha))

    badge_text = (hook_badge or "PC GAMING NEWS").strip().upper()[:26]
    # Accent color by category
    if "FREE" in badge_text:
        pill_bg = (16, 185, 129, 255)   # Emerald green
    elif "DEAL" in badge_text or "SALE" in badge_text:
        pill_bg = (245, 158, 11, 255)   # Vivid amber
    else:
        pill_bg = (239, 68, 68, 255)    # Breaking news red

    f_badge = _load_font(34)
    bb = draw.textbbox((0, 0), badge_text, font=f_badge)
    bw, bh = bb[2] - bb[0], bb[3] - bb[1]
    pad_x, pad_y = 32, 16
    px1 = (W - (bw + pad_x * 2)) // 2
    py1 = 165
    px2, py2 = px1 + bw + pad_x * 2, py1 + bh + pad_y * 2
    draw.rounded_rectangle([px1, py1, px2, py2], radius=999, fill=pill_bg)
    draw.text((px1 + pad_x, py1 + pad_y - bb[1]), badge_text, font=f_badge, fill=(255, 255, 255, 255))

    # Auto-wrapped bold headline
    head = (headline or "PC Gaming Update").strip()
    f_head = _load_font(56)
    lines = textwrap.wrap(head, width=22)[:3]
    y_cursor = py2 + 34
    for line in lines:
        lb = draw.textbbox((0, 0), line, font=f_head)
        lw, lh = lb[2] - lb[0], lb[3] - lb[1]
        lx = (W - lw) // 2
        # Soft drop shadow
        draw.text((lx + 3, y_cursor + 4), line, font=f_head, fill=(0, 0, 0, 210))
        draw.text((lx, y_cursor), line, font=f_head, fill=(255, 255, 255, 255))
        y_cursor += lh + 18

    # Subtle 911STUDIO watermark near bottom safe area
    f_wm = _load_font(28)
    wm = "911STUDIO"
    wb = draw.textbbox((0, 0), wm, font=f_wm)
    wx = (W - (wb[2] - wb[0])) // 2
    draw.text((wx, H - 175), wm, font=f_wm, fill=(255, 255, 255, 165))

    overlay.save(out_png, format="PNG")


def build_base_video_from_image(img_path: Path, duration: float, out_mp4: Path) -> None:
    # Blurred full-bleed background PNG (static, fast!)
    with Image.open(img_path) as im:
        rgb = im.convert("RGB")
        # Cover-crop to 1080x1920 for backdrop
        scale = max(W / rgb.width, H / rgb.height)
        bg = rgb.resize((int(rgb.width * scale) + 2, int(rgb.height * scale) + 2), Image.LANCZOS)
        left = (bg.width - W) // 2
        top = (bg.height - H) // 2
        bg = bg.crop((left, top, left + W, top + H)).filter(ImageFilter.GaussianBlur(radius=34))
        # Darken backdrop slightly for cinematic contrast
        dark = Image.new("RGB", (W, H), (10, 12, 22))
        bg = Image.blend(bg, dark, 0.45)
        bg_path = WORK / "backdrop.jpg"
        bg.save(bg_path, format="JPEG", quality=92)

        # Prepare foreground card (fit width to 1020px) for crisp Ken Burns zoom
        fg_w = 1020
        fg_h = int(rgb.height * (fg_w / rgb.width))
        fg_h = min(fg_h, 900)
        fg = rgb.resize((fg_w, fg_h), Image.LANCZOS)
        # Upscale slightly so zoompan is razor sharp
        fg_big = fg.resize((int(fg_w * 1.15), int(fg_h * 1.15)), Image.LANCZOS)
        fg_path = WORK / "fg_card.jpg"
        fg_big.save(fg_path, format="JPEG", quality=95)

    frames = max(30, int((duration + 0.5) * FPS))
    fc = (
        f"[1:v]zoompan=z='min(zoom+0.00045,1.12)':"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"d={frames}:s={fg_w}x{fg_h}:fps={FPS}[fg];"
        f"[0:v][fg]overlay=(W-w)/2:(H-h)/2-30,format=yuv420p[v]"
    )
    run([
        "ffmpeg", "-y",
        "-loop", "1", "-framerate", str(FPS), "-i", str(bg_path),
        "-i", str(fg_path),
        "-filter_complex", fc,
        "-map", "[v]",
        "-t", f"{duration + 0.4:.2f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
        "-pix_fmt", "yuv420p", "-r", str(FPS),
        str(out_mp4),
    ])


def build_base_video_from_clip(clip_mp4: Path, duration: float, out_mp4: Path, portrait_fill: bool = False) -> None:
    if portrait_fill:
        fc = (
            f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
            f"crop={W}:{H},eq=brightness=-0.08:saturation=1.08,format=yuv420p[v]"
        )
    else:
        # Sharp zoomed landscape gameplay centered over moody blurred gameplay backdrop
        fc = (
            f"[0:v]split=2[bg0][fg0];"
            f"[bg0]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
            f"boxblur=28:2,eq=brightness=-0.28:saturation=1.12[bg];"
            f"[fg0]scale={W}:-2:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2-25,format=yuv420p[v]"
        )

    cmd = [
        "ffmpeg", "-y",
        "-stream_loop", "-1", "-i", str(clip_mp4),
        "-filter_complex", fc,
        "-map", "[v]",
    ]
    if ffprobe_has_audio(clip_mp4) and not portrait_fill:
        cmd += ["-map", "0:a:0", "-af", "volume=0.10", "-c:a", "aac", "-b:a", "128k"]
    else:
        cmd += ["-an"]
    cmd += [
        "-t", f"{duration + 0.4:.2f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
        "-pix_fmt", "yuv420p", "-r", str(FPS),
        str(out_mp4),
    ]
    run(cmd)


def build_fallback_card_video(duration: float, out_mp4: Path) -> None:
    # Clean dark esports gradient backdrop
    img = Image.new("RGB", (W, H), (12, 16, 30))
    draw = ImageDraw.Draw(img)
    for y in range(H):
        t = y / H
        r = int(12 + 22 * (1 - t))
        g = int(16 + 10 * t)
        b = int(34 + 36 * t)
        draw.line([(0, y), (W, y)], fill=(r, g, b))
    card_path = WORK / "fallback_bg.jpg"
    img.save(card_path, format="JPEG", quality=92)
    run([
        "ffmpeg", "-y",
        "-loop", "1", "-framerate", str(FPS), "-i", str(card_path),
        "-t", f"{duration + 0.4:.2f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
        "-pix_fmt", "yuv420p", "-r", str(FPS),
        str(out_mp4),
    ])


def compose_final_reel(
    base_mp4: Path,
    voice_mp3: Path,
    overlay_png: Path,
    captions_ass: Path,
    duration: float,
    out_mp4: Path,
) -> None:
    # Escape path for ffmpeg ass filter (Linux paths are clean)
    ass_arg = str(captions_ass).replace("\\", "/")
    has_bg_audio = ffprobe_has_audio(base_mp4)

    fc_video = (
        f"[0:v][2:v]overlay=0:0[ov];"
        f"[ov]ass={ass_arg}:fontsdir=fonts,format=yuv420p[vout]"
    )
    if has_bg_audio:
        fc_audio = "[0:a][1:a]amix=inputs=2:duration=longest:dropout_transition=2:normalize=0[aout]"
    else:
        fc_audio = "[1:a]volume=1.0[aout]"

    run([
        "ffmpeg", "-y",
        "-i", str(base_mp4),
        "-i", str(voice_mp3),
        "-i", str(overlay_png),
        "-filter_complex", f"{fc_video};{fc_audio}",
        "-map", "[vout]", "-map", "[aout]",
        "-t", f"{duration + 0.35:.2f}",
        "-c:v", "libx264", "-preset", "medium", "-crf", "21",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        str(out_mp4),
    ])


def main() -> None:
    draft_id = os.getenv("DRAFT_ID", "reel_manual").strip()
    hook_badge = os.getenv("HOOK_BADGE", "PC GAMING NEWS").strip()
    headline = os.getenv("HEADLINE", "Big PC Gaming Update").strip()
    script = os.getenv("SCRIPT", "").strip()
    caption = os.getenv("CAPTION", "").strip()
    primary_game = os.getenv("PRIMARY_GAME", "").strip()
    steam_appid = os.getenv("STEAM_APPID", "").strip()
    image_url = os.getenv("IMAGE_URL", "").strip()
    source_url = os.getenv("SOURCE_URL", "").strip()
    tts_pref = os.getenv("TTS_PROVIDER", "auto").strip()

    if not script:
        raise ValueError("SCRIPT input is required.")

    print(f"=== Rendering Reel {draft_id} ===", flush=True)
    voice_mp3 = WORK / "voice.mp3"
    tts_used = generate_voiceover(script, tts_pref, voice_mp3)
    audio_dur = ffprobe_duration(voice_mp3)
    if audio_dur < 2.0:
        raise RuntimeError(f"Generated voiceover too short: {audio_dur:.2f}s")
    print(f"[Audio] Duration: {audio_dur:.2f}s via {tts_used}", flush=True)

    # Captions
    words = extract_word_timings(voice_mp3, script, audio_dur)
    captions_ass = WORK / "captions.ass"
    write_ass_captions(words, captions_ass)

    # Overlay
    overlay_png = WORK / "overlay.png"
    build_overlay_png(hook_badge, headline, overlay_png)

    # Visual 3-tier fallback
    base_mp4 = WORK / "base.mp4"
    visual_source = None

    if not steam_appid and primary_game:
        steam_appid = lookup_steam_appid(primary_game) or ""

    if steam_appid:
        trailer_mp4 = WORK / "trailer.mp4"
        label = fetch_steam_trailer(steam_appid, audio_dur, trailer_mp4)
        if label:
            build_base_video_from_clip(trailer_mp4, audio_dur, base_mp4, portrait_fill=False)
            visual_source = label

    if not visual_source and image_url:
        img_path = WORK / "article.jpg"
        if download_image(image_url, img_path):
            build_base_video_from_image(img_path, audio_dur, base_mp4)
            visual_source = "Article/Storefront Image (Ken Burns)"

    if not visual_source:
        pexels_mp4 = WORK / "pexels.mp4"
        label = fetch_pexels_broll(pexels_mp4, audio_dur)
        if label:
            build_base_video_from_clip(pexels_mp4, audio_dur, base_mp4, portrait_fill=True)
            visual_source = label

    if not visual_source:
        build_fallback_card_video(audio_dur, base_mp4)
        visual_source = "Branded Card Fallback"

    out_dir = Path("out")
    out_dir.mkdir(exist_ok=True)
    final_mp4 = out_dir / f"{draft_id}.mp4"
    compose_final_reel(base_mp4, voice_mp3, overlay_png, captions_ass, audio_dur, final_mp4)

    final_dur = ffprobe_duration(final_mp4)
    size_mb = round(final_mp4.stat().st_size / (1024 * 1024), 2)
    meta = {
        "draft_id": draft_id,
        "hook_badge": hook_badge,
        "headline": headline,
        "caption": caption,
        "source_url": source_url,
        "tts_used": tts_used,
        "visual_source": visual_source,
        "duration_sec": round(final_dur, 1),
        "size_mb": size_mb,
        "filename": final_mp4.name,
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"=== Done: {final_mp4} ({final_dur:.1f}s, {size_mb} MB) ===", flush=True)


if __name__ == "__main__":
    main()
