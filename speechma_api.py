import os
import re
import time
import uuid
import base64
import asyncio
import tempfile
from typing import Optional

import ddddocr
from fastapi import FastAPI, HTTPException, BackgroundTasks, UploadFile, File, Form
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout

app = FastAPI(title="Speechma Local Wrapper API")
ocr = ddddocr.DdddOcr(show_ad=False)
ocr.set_ranges("0123456789")  # every Speechma captcha is 5 digits

BASE_URL = "https://speechma.com"

# Downloaded audio is written here and removed again after the response is sent.
# Set SPEECHMA_OUTPUT_DIR to keep files somewhere else; "." means this folder.
OUTPUT_DIR = os.environ.get("SPEECHMA_OUTPUT_DIR", ".")
if OUTPUT_DIR not in ("", "."):
    os.makedirs(OUTPUT_DIR, exist_ok=True)

RESULT_TIMEOUT = int(os.environ.get("SPEECHMA_RESULT_TIMEOUT", "600"))
TTS_TIMEOUT = int(os.environ.get("SPEECHMA_TTS_TIMEOUT", "420"))


class TTSRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)
    voice: str = Field(default="Karan", description="Voice name, e.g. Karan, Madhur, Swara")


# ------------------------------------------------------------------------- files

def cleanup_file(path: str):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _output_path(suggested_name: str) -> str:
    name = os.path.basename(suggested_name or "")
    stem, ext = os.path.splitext(name)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("_")[:60] or "speechma"
    ext = ext or ".mp3"
    return os.path.join(OUTPUT_DIR, f"{uuid.uuid4().hex[:8]}_{safe}{ext}")


async def _save_upload(upload: UploadFile) -> str:
    suffix = os.path.splitext(upload.filename or "")[1] or ".bin"
    fd, path = tempfile.mkstemp(suffix=suffix)
    with os.fdopen(fd, "wb") as fh:
        fh.write(await upload.read())
    return path


# ----------------------------------------------------------------------- captcha

# Every captcha is served as a PNG/JPEG data URI; a grey SVG placeholder comes first.
_CAPTCHA_IMAGE = re.compile(r"data:image/(?:png|jpe?g);base64,")

_SET_INPUT_JS = (
    "(el, v) => { el.value = v;"
    " el.dispatchEvent(new Event('input', {bubbles: true}));"
    " el.dispatchEvent(new Event('change', {bubbles: true})); }"
)


def _ocr_digits(img_bytes: bytes) -> str:
    """Reads the 5 digits and votes over upscaled/thresholded copies of the image.

    The captcha is only 130x36, so a single pass often drops a digit; the variants
    disagree on the noisy ones and the majority answer is the reliable one.
    """
    variants = [img_bytes]
    try:
        import io
        from PIL import Image, ImageOps

        im = Image.open(io.BytesIO(img_bytes)).convert("L")
        for scale in (2, 3, 4):
            big = ImageOps.autocontrast(
                im.resize((im.width * scale, im.height * scale), Image.LANCZOS)
            )
            for threshold in (120, 160, 200):
                bw = big.point(lambda p, t=threshold: 0 if p < t else 255)
                buf = io.BytesIO()
                bw.save(buf, format="PNG")
                variants.append(buf.getvalue())
    except Exception as e:  # Pillow missing or an unusable image
        print(f"[CAPTCHA] preprocessing skipped: {e}")

    votes = {}
    for img in variants:
        digits = "".join(re.findall(r"\d", ocr.classification(img)))
        if digits:
            votes[digits] = votes.get(digits, 0) + 1

    if not votes:
        return ""
    five = {k: v for k, v in votes.items() if len(k) == 5}
    best = max(five or votes, key=lambda k: (votes[k], len(k)))
    print(f"[CAPTCHA] OCR vote: {votes} -> '{best}'")
    return best


async def _read_captcha(img) -> str:
    """Waits for the real captcha picture and reads its digits."""
    src = ""
    for _ in range(40):
        src = await img.get_attribute("src") or ""
        if _CAPTCHA_IMAGE.match(src):
            break
        await asyncio.sleep(0.5)
    match = _CAPTCHA_IMAGE.match(src)
    if not match:
        return ""
    return _ocr_digits(base64.b64decode(src[match.end():]))


class _Captcha:
    """A form's captcha widget: image, code input, and refresh button."""

    async def src(self) -> str:
        return await self.img.get_attribute("src") or ""

    async def refresh(self, previous_src: str) -> str:
        """Clicks refresh and waits for a genuinely new image.

        The site rate-limits new codes (HTTP 429), in which case the old picture
        stays on screen; retrying with the same digits could never succeed.
        """
        for _ in range(3):
            if await self.refresh_button.count():
                await self.refresh_button.click(force=True)
            end = time.time() + 12
            while time.time() < end:
                src = await self.src()
                if _CAPTCHA_IMAGE.match(src) and src != previous_src:
                    return src
                await asyncio.sleep(0.5)
            await asyncio.sleep(3)
        return await self.src()


class PanelCaptcha(_Captcha):
    """Captcha of a tool panel, rendered by the site's [data-mtc-*] widget."""

    def __init__(self, form):
        self.form = form
        self.img = form.locator("[data-mtc-img]").first
        self.input = form.locator("[data-mtc-input]").first
        self.refresh_button = form.locator("[data-mtc-refresh]").first

    async def fill(self, code: str) -> None:
        # The real input is visually hidden behind the .mtc-display boxes, so it is
        # filled through the DOM instead of clicking it.
        await self.input.evaluate(_SET_INPUT_JS, code)

    async def started(self) -> bool:
        return await self.form.evaluate("el => el.dataset.mtBusy === '1'")


class TtsCaptcha(_Captcha):
    """Captcha of the homepage TTS form: plain #captchaImg / #captchaInput."""

    def __init__(self, form):
        self.img = form.locator("#captchaImg").first
        self.input = form.locator("#captchaInput").first
        self.refresh_button = form.locator("#captchaRefresh").first
        self.submit_button = form.locator("#convertButton").first

    async def fill(self, code: str) -> None:
        await self.input.fill("")
        await self.input.type(code, delay=50)

    async def started(self) -> bool:
        # "Generate Audio" stays put on a rejected code; it only becomes
        # "Processing…" once the request is actually accepted.
        return "processing" in (await self.submit_button.inner_text()).lower()


# ----------------------------------------------------------------------- results

async def _result_error(page, results_id: str) -> str:
    err = page.locator(f"#{results_id} .mt-result-status.mt-error")
    if await err.count():
        return (await err.first.inner_text()).strip()
    return ""


async def _wait_started(page, results_id: str, captcha: _Captcha, seconds: float = 10.0) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if await page.locator(f"#{results_id} .generated-audio").count():
            return True
        if await captcha.started():
            return True
        err = await _result_error(page, results_id)
        if err:
            raise RuntimeError(err)
        await asyncio.sleep(0.4)
    return False


async def _submit_tool(page, form, results_id: str, captcha: _Captcha) -> None:
    """Types the captcha, submits, and retries with a fresh code if it was rejected."""
    submit = form.locator('button[type="submit"]').first
    used = set()
    for attempt in range(8):
        src = await captcha.src()
        code = await _read_captcha(captcha.img)
        if len(code) == 5 and code not in used:
            used.add(code)
            await captcha.fill(code)
            # Some panels show a one-time "terms" dialog that swallows the first
            # submit; this flag is what that guard sets once it is accepted.
            await form.evaluate("el => { el._smvOk = true; }")
            await submit.click()
            if await _wait_started(page, results_id, captcha):
                return
            print(f"[CAPTCHA] Attempt {attempt + 1}: code '{code}' rejected, refreshing...")
        else:
            print(f"[CAPTCHA] Attempt {attempt + 1}: stale/unreadable code '{code}', refreshing...")
        await captcha.refresh(src)
        await asyncio.sleep(1)
    raise RuntimeError("Failed to solve CAPTCHA after 8 attempts.")


async def _wait_card(page, results_id: str, timeout: int):
    end = time.time() + timeout
    while time.time() < end:
        card = page.locator(f"#{results_id} .generated-audio")
        if await card.count():
            return card.last
        err = await _result_error(page, results_id)
        if err:
            raise RuntimeError(err)
        await asyncio.sleep(1)
    raise RuntimeError("Timed out waiting for the generated result.")


async def _download_card(card, suggested: str) -> str:
    btn = card.locator(".download-btn").first
    if await btn.count() == 0:
        raise RuntimeError("The result card appeared, but it has no download button.")
    await btn.scroll_into_view_if_needed()
    async with card.page.expect_download(timeout=90_000) as info:
        await btn.click()
    download = await info.value
    file_path = _output_path(download.suggested_filename or suggested)
    await download.save_as(file_path)
    return file_path


# ------------------------------------------------------------- generic UI runner

async def run_tool(
    *,
    page_path: str,
    panel_id: str,
    form_selector: str,
    results_id: str,
    prepare,
    subpanel: Optional[str] = None,
    as_text: bool = False,
    timeout: int = RESULT_TIMEOUT,
    captcha=PanelCaptcha,
    download_name: str = "speechma_result.mp3",
):
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(accept_downloads=True)
        page = await context.new_page()
        try:
            await page.goto(BASE_URL + page_path, wait_until="domcontentloaded", timeout=60000)

            if subpanel:
                tab = page.locator(f'[data-subpanel="{subpanel}"]').first
                await tab.wait_for(state="visible", timeout=30000)
                await tab.click()
                await page.wait_for_timeout(400)

            panel = page.locator(panel_id).first
            await panel.wait_for(state="visible", timeout=30000)

            form = page.locator(form_selector).first
            await form.wait_for(state="visible", timeout=30000)

            await prepare(panel, form)
            await _submit_tool(page, form, results_id, captcha(form))
            card = await _wait_card(page, results_id, timeout)

            if as_text:
                preview = card.locator(".mt-text-preview").first
                text = await preview.inner_text() if await preview.count() else await card.inner_text()
                return {"text": text.strip()}

            return await _download_card(card, download_name)
        except PlaywrightTimeout as e:
            raise RuntimeError(f"Playwright timeout: {e}")
        finally:
            await browser.close()


async def _set_audio(panel, field: str, *, path: Optional[str] = None, url: Optional[str] = None):
    """Picks a file (or a pasted link) inside a tool's .mlt-audio-field block."""
    block = panel.locator(f'.mlt-audio-field[data-field="{field}"]').first
    if await block.count() == 0:
        raise RuntimeError(f"Audio field '{field}' was not found on the page.")

    mode = "url" if url else "file"
    radio = block.locator(f'input[type="radio"][value="{mode}"]').first
    if await radio.count():
        await radio.check(force=True)

    if url:
        await block.locator(".mlt-audio-url-input").first.fill(url)
    else:
        if not path:
            raise RuntimeError(f"An audio file is required for '{field}'.")
        await block.locator('input[type="file"]').first.set_input_files(path)


async def _prepare_voice_choice(form, language: Optional[str]):
    if language:
        sel = form.locator('select[name="language"]').first
        if await sel.count():
            await sel.select_option(language)


async def _select_tts_voice(page, voice: str) -> None:
    """Filters the (asynchronously rendered) voice list and clicks the exact name."""
    try:
        await page.locator("#voiceSearch").fill(voice, timeout=30000)
        await asyncio.sleep(0.8)
    except PlaywrightTimeout:
        pass

    for _ in range(30):
        option = page.locator(".voice-option").filter(has=page.get_by_text(voice, exact=True))
        if await option.count():
            try:
                await option.first.click(timeout=5000)
                return
            except PlaywrightTimeout:
                pass
        await asyncio.sleep(1)
    raise RuntimeError(f"Voice '{voice}' could not be selected in the voice list.")


# --------------------------------------------------------------------- endpoints

@app.post("/tts")
async def create_tts(req: TTSRequest, background_tasks: BackgroundTasks):
    try:
        async def prepare(panel, form):
            await form.locator("#textInput").fill(req.text)
            await _select_tts_voice(form.page, req.voice)

        file_path = await run_tool(
            page_path="/",
            panel_id="#ttsForm",
            form_selector="#ttsForm",
            results_id="generatedAudioContainer",
            captcha=TtsCaptcha,
            prepare=prepare,
            timeout=TTS_TIMEOUT,
            download_name=f"{req.voice.lower()}_output.mp3",
        )
        background_tasks.add_task(cleanup_file, file_path)
        return FileResponse(
            path=file_path,
            media_type="audio/mpeg",
            filename=f"{req.voice.lower()}_output.mp3",
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/clone")
async def create_clone(
    background_tasks: BackgroundTasks,
    text: str = Form(..., description="What the cloned voice should say"),
    sample: Optional[UploadFile] = File(None, description="5-30s voice sample"),
    sample_url: str = Form("", description="Direct link to a voice sample"),
    language: str = Form("english"),
    speed: str = Form("1"),
):
    tmp = []
    try:
        if not sample and not sample_url:
            raise HTTPException(status_code=422, detail="Provide 'sample' (file) or 'sample_url'.")
        path = await _save_upload(sample) if sample else None
        if path:
            tmp.append(path)

        async def prepare(panel, form):
            await _set_audio(panel, "init_audio", path=path, url=sample_url or None)
            await panel.locator("#clonePrompt").fill(text)
            await panel.locator("#cloneLanguage").select_option(language)
            await panel.locator("#cloneSpeed").select_option(str(speed))

        out = await run_tool(
            page_path="/voice-cloning",
            panel_id="#panel-cloning",
            form_selector="#cloneForm",
            results_id="clone-results",
            prepare=prepare,
            download_name="cloned_voice.mp3",
        )
        background_tasks.add_task(cleanup_file, out)
        return FileResponse(out, media_type="audio/mpeg", filename="cloned_voice.mp3")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        for f in tmp:
            cleanup_file(f)


@app.post("/design")
async def create_design(
    background_tasks: BackgroundTasks,
    description: str = Form(..., description="Voice description, e.g. deep calm male news anchor"),
    text: str = Form(..., description="What the designed voice should say"),
    language: str = Form("english"),
):
    try:
        async def prepare(panel, form):
            await form.locator('textarea[name="voice_description"]').fill(description)
            await form.locator('textarea[name="prompt"]').fill(text)
            await _prepare_voice_choice(form, language)

        out = await run_tool(
            page_path="/voice-design",
            panel_id="#panel-design",
            form_selector="#panel-design form",
            results_id="design-results",
            prepare=prepare,
            download_name="designed_voice.mp3",
        )
        background_tasks.add_task(cleanup_file, out)
        return FileResponse(out, media_type="audio/mpeg", filename="designed_voice.mp3")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/changer")
async def create_changer(
    background_tasks: BackgroundTasks,
    source: Optional[UploadFile] = File(None, description="Audio to convert"),
    source_url: str = Form(""),
    target_sample: Optional[UploadFile] = File(None, description="5-30s target voice sample"),
    target_url: str = Form(""),
    language: str = Form("english"),
):
    tmp = []
    try:
        if not source and not source_url:
            raise HTTPException(status_code=422, detail="Provide 'source' (file) or 'source_url'.")
        if not target_sample and not target_url:
            raise HTTPException(status_code=422, detail="Provide 'target_sample' (file) or 'target_url'.")

        src_path = await _save_upload(source) if source else None
        tgt_path = await _save_upload(target_sample) if target_sample else None
        tmp = [x for x in (src_path, tgt_path) if x]

        async def prepare(panel, form):
            await _set_audio(panel, "init_audio", path=src_path, url=source_url or None)
            await _set_audio(panel, "target_audio", path=tgt_path, url=target_url or None)
            await _prepare_voice_choice(form, language)

        out = await run_tool(
            page_path="/voice-changer",
            panel_id="#panel-changer",
            form_selector="#panel-changer form",
            results_id="changer-results",
            prepare=prepare,
            download_name="changed_voice.mp3",
        )
        background_tasks.add_task(cleanup_file, out)
        return FileResponse(out, media_type="audio/mpeg", filename="changed_voice.mp3")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        for f in tmp:
            cleanup_file(f)


@app.post("/stt")
async def create_stt(
    audio: Optional[UploadFile] = File(None),
    audio_url: str = Form(""),
    language: str = Form("en"),
    timestamps: str = Form("", description="'' for plain text or 'sentence'"),
):
    tmp = []
    try:
        if not audio and not audio_url:
            raise HTTPException(status_code=422, detail="Provide 'audio' (file) or 'audio_url'.")
        path = await _save_upload(audio) if audio else None
        if path:
            tmp.append(path)

        async def prepare(panel, form):
            await _set_audio(panel, "init_audio", path=path, url=audio_url or None)
            await form.locator('select[name="language"]').select_option(language)
            if timestamps:
                await form.locator('select[name="timestamp_level"]').select_option(timestamps)

        return await run_tool(
            page_path="/speech-to-text",
            panel_id="#panel-stt",
            form_selector="#panel-stt form",
            results_id="stt-results",
            prepare=prepare,
            as_text=True,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        for f in tmp:
            cleanup_file(f)


@app.post("/music")
async def create_music(
    background_tasks: BackgroundTasks,
    prompt: str = Form(..., description="Genre, instruments, mood, tempo"),
    duration: int = Form(60, ge=30, le=480),
):
    try:
        async def prepare(panel, form):
            await form.locator('input[name="prompt"]').fill(prompt)
            await form.locator('input[name="duration"]').fill(str(duration))

        out = await run_tool(
            page_path="/ai-music-generator",
            panel_id="#sub-music",
            form_selector="#sub-music form",
            results_id="music-results",
            subpanel="sub-music",
            prepare=prepare,
            download_name="music.mp3",
        )
        background_tasks.add_task(cleanup_file, out)
        return FileResponse(out, media_type="audio/mpeg", filename="music.mp3")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/sfx")
async def create_sfx(
    background_tasks: BackgroundTasks,
    prompt: str = Form(..., description="Describe the sound effect"),
    duration: int = Form(10, ge=3, le=15),
):
    try:
        async def prepare(panel, form):
            await form.locator('input[name="prompt"]').fill(prompt)
            await form.locator('input[name="duration"]').fill(str(duration))

        out = await run_tool(
            page_path="/ai-music-generator",
            panel_id="#sub-sfx",
            form_selector="#sub-sfx form",
            results_id="sfx-results",
            subpanel="sub-sfx",
            prepare=prepare,
            download_name="sfx.mp3",
        )
        background_tasks.add_task(cleanup_file, out)
        return FileResponse(out, media_type="audio/mpeg", filename="sfx.mp3")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/song")
async def create_song(
    background_tasks: BackgroundTasks,
    caption: str = Form(..., description="Style: female vocal, pop, piano..."),
    lyrics: str = Form("", description="Your own lyrics (optional)"),
    prompt: str = Form("", description="Topic, when lyrics are generated for you"),
    duration: int = Form(90, ge=30, le=480),
    language: str = Form("", description="Language code, e.g. en, hi, bn"),
    instrumental: bool = Form(False),
):
    try:
        async def prepare(panel, form):
            await form.locator('input[name="caption"]').fill(caption)
            if lyrics:
                await form.locator('input[name="lyrics_generation"][value="0"]').check(force=True)
                await form.locator('textarea[name="lyrics"]').fill(lyrics)
            elif prompt:
                await form.locator('input[name="lyrics_generation"][value="1"]').check(force=True)
                await form.locator('input[name="prompt"]').fill(prompt)
            await form.locator('input[name="duration"]').fill(str(duration))
            if language:
                await form.locator('select[name="language"]').select_option(language)
            if instrumental:
                await form.locator('input[name="instrumental"]').check(force=True)

        out = await run_tool(
            page_path="/ai-music-generator",
            panel_id="#sub-song",
            form_selector="#sub-song form",
            results_id="song-results",
            subpanel="sub-song",
            prepare=prepare,
            timeout=900,
            download_name="song.mp3",
        )
        background_tasks.add_task(cleanup_file, out)
        return FileResponse(out, media_type="audio/mpeg", filename="song.mp3")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/lyrics")
async def create_lyrics(
    prompt: str = Form(..., description="Topic or theme"),
    language: str = Form("en"),
    length: str = Form("short", description="'short' or 'long'"),
):
    try:
        async def prepare(panel, form):
            await form.locator('input[name="prompt"]').fill(prompt)
            await form.locator('select[name="language"]').select_option(language)
            await form.locator('select[name="length"]').select_option(length)

        return await run_tool(
            page_path="/ai-music-generator",
            panel_id="#sub-lyrics",
            form_selector="#sub-lyrics form",
            results_id="lyrics-results",
            subpanel="sub-lyrics",
            prepare=prepare,
            as_text=True,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/health")
async def health():
    return {"ok": True, "output_dir": os.path.abspath(OUTPUT_DIR)}
