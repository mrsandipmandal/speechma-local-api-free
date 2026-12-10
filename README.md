# Speechma Local API

A local FastAPI wrapper for [speechma.com](https://speechma.com), so you can use its audio tools from your own scripts, apps, or `curl` calls on your own machine.

It runs the Speechma web UI in a headless browser, fills the form for you, reads the captcha with OCR, downloads the result, and returns it as an MP3 file — or as JSON text for transcription and lyrics.

**Endpoints:** Text-to-Speech, Voice Cloning, Voice Design, Voice Changer, Speech to Text, Music, Sound Effects, Song, and Lyrics.

> Note: This is a personal-use local tool. It needs internet access to speechma.com and an installed Chromium browser (Playwright installs one for you). Rules, limits, and availability are controlled by Speechma, not by this project.

## Requirements

- Python 3.10 or newer
- Internet connection (every request drives speechma.com live in a browser)
- About a few hundred MB of disk for the browser and OCR models

## Install

```bash
git clone https://github.com/mrsandipmandal/speechma-local-api-free.git
cd speechma-local-api-free

python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate

pip install -r requirements.txt
python -m playwright install chromium
```

On Linux you may also need the browser's system libraries:

```bash
python -m playwright install --with-deps chromium
```

## Run

```bash
uvicorn speechma_api:app --host 127.0.0.1 --port 8000
```

Then open:

- API docs (Swagger): http://127.0.0.1:8000/docs
- Health check: http://127.0.0.1:8000/health

```bash
curl http://127.0.0.1:8000/health
# {"ok":true,"output_dir":"/path/to/this/folder"}
```

## Use it

Base URL for all examples below: `http://127.0.0.1:8000`

Most endpoints return an **MP3 file**. Two endpoints return **JSON**: `/stt` and `/lyrics`.

### Text to Speech — `POST /tts`

```bash
curl -X POST http://127.0.0.1:8000/tts \
  -H 'Content-Type: application/json' \
  -d '{"text":"Hello, this is a test.","voice":"Karan"}' \
  -o generated_audio/sample_tts.mp3
```

| Field | Type | Required | Notes |
|---|---|---|---|
| `text` | string | yes | 1–2000 characters |
| `voice` | string | no, default `Karan` | Voice name, e.g. `Karan`, `Madhur`, `Swara` |

### Voice Cloning — `POST /clone`

Give a 5–30 second voice sample (file upload **or** a direct link), plus the text it should say.

```bash
curl -X POST http://127.0.0.1:8000/clone \
  -F sample=@generated_audio/sample.wav \
  -F text="This is a test of the cloned voice." \
  -F language=english \
  -o generated_audio/sample_clone.mp3
```

Or with a link instead of a file: `-F sample_url="https://example.com/voice.mp3"`

| Field | Type | Required | Notes |
|---|---|---|---|
| `text` | string | yes | What the cloned voice should say |
| `sample` | file | one of `sample` / `sample_url` | 5–30 s voice sample |
| `sample_url` | string | one of `sample` / `sample_url` | Direct link to a voice sample |
| `language` | string | no, default `english` | |
| `speed` | string | no, default `1` | |

### Voice Design — `POST /design`

Describe a voice, then give it text to say.

```bash
curl -X POST http://127.0.0.1:8000/design \
  -F description="deep calm male news anchor voice" \
  -F text="Breaking news, this is your evening update." \
  -o generated_audio/sample_design.mp3
```

| Field | Type | Required | Notes |
|---|---|---|---|
| `description` | string | yes | Voice description |
| `text` | string | yes | What the designed voice should say |
| `language` | string | no, default `english` | |

### Voice Changer — `POST /changer`

Convert one audio file into a target voice. Both files can be uploads or links.

```bash
curl -X POST http://127.0.0.1:8000/changer \
  -F source=@generated_audio/sample.wav \
  -F target_sample=@generated_audio/sample.wav \
  -o generated_audio/sample_changer.mp3
```

| Field | Type | Required | Notes |
|---|---|---|---|
| `source` | file | one of `source` / `source_url` | Audio to convert |
| `source_url` | string | one of `source` / `source_url` | |
| `target_sample` | file | one of `target_sample` / `target_url` | 5–30 s target voice sample |
| `target_url` | string | one of `target_sample` / `target_url` | |
| `language` | string | no, default `english` | |

### Speech to Text — `POST /stt`

Returns JSON: `{"text": "..."}`

```bash
curl -X POST http://127.0.0.1:8000/stt \
  -F audio=@generated_audio/sample.wav \
  -F language=en
# {"text":"Hello from the sample test."}
```

| Field | Type | Required | Notes |
|---|---|---|---|
| `audio` | file | one of `audio` / `audio_url` | Audio to transcribe |
| `audio_url` | string | one of `audio` / `audio_url` | |
| `language` | string | no, default `en` | |
| `timestamps` | string | no | `""` for plain text, or `sentence` |

### Music — `POST /music`

```bash
curl -X POST http://127.0.0.1:8000/music \
  -F prompt="upbeat pop instrumental, piano and drums" \
  -F duration=30 \
  -o generated_audio/sample_music.mp3
```

| Field | Type | Required | Notes |
|---|---|---|---|
| `prompt` | string | yes | Genre, instruments, mood, tempo |
| `duration` | int | no, default `60` | 30–480 seconds |

### Sound Effects (SFX) — `POST /sfx`

```bash
curl -X POST http://127.0.0.1:8000/sfx \
  -F prompt="thunder and rain" \
  -F duration=5 \
  -o generated_audio/sample_sfx.mp3
```

| Field | Type | Required | Notes |
|---|---|---|---|
| `prompt` | string | yes | Describe the sound effect |
| `duration` | int | no, default `10` | 3–15 seconds |

### Song — `POST /song`

Give a style `caption`, and either your own `lyrics` or a `prompt` topic for generated lyrics.

```bash
curl -X POST http://127.0.0.1:8000/song \
  -F caption="happy pop with female vocal" \
  -F prompt="a happy birthday song for Rina" \
  -F duration=30 \
  -o generated_audio/sample_song.mp3
```

| Field | Type | Required | Notes |
|---|---|---|---|
| `caption` | string | yes | Style, e.g. `female vocal, pop, piano` |
| `lyrics` | string | no | Your own lyrics; overrides `prompt` |
| `prompt` | string | no | Topic, when lyrics are generated for you |
| `duration` | int | no, default `90` | 30–480 seconds |
| `language` | string | no | Language code, e.g. `en`, `hi`, `bn` |
| `instrumental` | bool | no, default `false` | |

### Lyrics — `POST /lyrics`

Returns JSON: `{"text": "..."}`

```bash
curl -X POST http://127.0.0.1:8000/lyrics \
  -F prompt="a birthday song for a friend named Rina" \
  -F language=en \
  -F length=short
```

| Field | Type | Required | Notes |
|---|---|---|---|
| `prompt` | string | yes | Topic or theme |
| `language` | string | no, default `en` | |
| `length` | string | no, default `short` | `short` or `long` |

### Python example

```python
import requests

r = requests.post(
    "http://127.0.0.1:8000/tts",
    json={"text": "Hello from Python.", "voice": "Karan"},
    timeout=600,
)
r.raise_for_status()
open("sample_tts.mp3", "wb").write(r.content)
```

## Settings (environment variables)

| Variable | Default | What it does |
|---|---|---|
| `SPEECHMA_OUTPUT_DIR` | `.` (project folder) | Folder for downloaded audio before it is sent back. Files are deleted right after the response is sent. Set e.g. `generated_audio` to keep a visible folder. |
| `SPEECHMA_RESULT_TIMEOUT` | `600` | Seconds to wait for a tool result (music, song, changer can take a while). |
| `SPEECHMA_TTS_TIMEOUT` | `420` | Seconds to wait for a TTS result. |

Example:

```bash
SPEECHMA_OUTPUT_DIR=generated_audio uvicorn speechma_api:app --host 127.0.0.1 --port 8000
```

## How it works

1. The API opens the right Speechma page in a headless Chromium (Playwright).
2. It fills the form, including any uploaded file or link.
3. It reads the 5-digit captcha image with OCR ([ddddocr](https://github.com/sml2h3/ddddocr)). The captcha picture is small (130×36), so the code votes over several scaled and thresholded copies of the same image and keeps the most common 5-digit answer. If the site rejects a code, it refreshes the captcha and retries, up to 8 times.
4. It waits for the result card, downloads the MP3, returns it to you, then deletes the temp file.

All endpoints run one shared flow (`run_tool` in `speechma_api.py`), so behaviour is the same everywhere. `/stt` and `/lyrics` return the result card's text as JSON instead of a file.

`GET /health` returns `{"ok": true, "output_dir": "..."}` so you can confirm the server is up and see where temp files go.

## Good to know

- **It is slow by nature.** Typical times seen in testing: lyrics ~7 s, design ~7 s, STT ~10 s, clone ~60 s, changer ~36–100 s, music ~90 s, song ~80 s, TTS and SFX can take 2–3 minutes. Set your HTTP client timeout high (600 s or more).
- **One request at a time per tool is safest.** Each call opens a fresh browser. Parallel calls work but are heavier on CPU and on Speechma's rate limits.
- **Captcha rate limits exist.** If Speechma answers `429`, the old captcha picture stays on screen. The code detects this and keeps retrying with a genuinely new picture.
- **Results are returned, not kept.** The downloaded MP3 is deleted after the response is sent. Save the response body yourself (`curl -o ...` as in the examples) if you want to keep the file.
- **If the site changes its layout**, a tool may fail with a timeout or an element error. The fix is usually a selector update in `speechma_api.py`.

## Project layout

```
speechma_api.py     The whole API: endpoints, browser runner, captcha OCR
requirements.txt    Python dependencies
generated_audio/    Example/test output folder (not tracked by git)
```

## Troubleshooting

| Problem | Fix |
|---|---|
| `BrowserType.launch: Executable doesn't exist` | Run `python -m playwright install chromium` (see Install above). |
| `Failed to solve CAPTCHA after 8 attempts` | Check your internet connection and retry. Speechma may be rate-limiting; wait a minute and try again. |
| `Timed out waiting for the generated result` | The tool is slow or the site is busy. Raise `SPEECHMA_RESULT_TIMEOUT` and retry. |
| `Voice '…' could not be selected` | Use the exact voice name as shown on speechma.com (for example `Karan`). |
| Port 8000 already in use | Start on another port: `uvicorn speechma_api:app --host 127.0.0.1 --port 8001` |

## License

No license file is included yet. All rights reserved by the author unless stated otherwise. Speechma and its content belong to their respective owners; this project is an unofficial local wrapper and is not affiliated with Speechma.
