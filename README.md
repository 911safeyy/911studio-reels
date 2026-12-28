# 911Studio Reels Renderer

Free cloud `1080x1920` Reel renderer orchestrated by **viaSocket** and executed on **GitHub Actions** (zero watermarks, PC stays off).

## Pipeline
1. **Voiceover auto-fallback:** `ElevenLabs` (`eleven_flash_v2_5`, 0.5 credits/char) -> `Cartesia Sonic` -> `Edge TTS` (unlimited free neural voice).
2. **Word-level captions:** `faster-whisper` (`base.en`) generates synced bold uppercase `.ass` subtitles with active-word yellow highlight.
3. **Real visuals (no AI slop):**
   - Tier 1: Official **Steam** gameplay trailer (`hls_h264` or `mp4`/`webm`) clipped and centered over a moody blurred gameplay backdrop.
   - Tier 2: Real **press/article/storefront image** with smooth Ken Burns zoom.
   - Tier 3: Optional **Pexels** vertical gaming B-roll (if `PEXELS_API_KEY` is configured).
   - Tier 4: Clean dark branded card fallback.
4. **Delivery:** Uploads the MP4 to a GitHub Release asset (auto-deleted after 14 days) and POSTs metadata + direct HTTPS MP4 URL back to `VIASOCKET_CALLBACK_URL`.

## Required GitHub Secrets (`Settings -> Secrets and variables -> Actions`)
| Secret | Required? | Purpose |
| --- | --- | --- |
| `VIASOCKET_CALLBACK_URL` | Yes | viaSocket Flow R2 webhook URL (sends finished Reel preview to Discord) |
| `ELEVENLABS_API_KEY` | Recommended | ElevenLabs API key (auto-falls back when free credits run out) |
| `ELEVENLABS_VOICE_ID` | Optional | Custom voice ID (defaults to `Adam`) |
| `CARTESIA_API_KEY` | Optional | Cartesia API key (20k free credits/mo fallback) |
| `CARTESIA_VOICE_ID` | Optional | Custom Cartesia voice ID |
| `PEXELS_API_KEY` | Optional | Free Pexels key for Tier 3 B-roll fallback |
| `EDGE_TTS_VOICE` | Optional | Defaults to `en-US-ChristopherNeural` |

> Never commit API keys into this repo — store them only in GitHub Actions Secrets.
