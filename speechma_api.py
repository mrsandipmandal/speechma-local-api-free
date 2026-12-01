import os
import re
import uuid
import asyncio
import ddddocr
from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout

app = FastAPI(title="Speechma Local Wrapper API")
ocr = ddddocr.DdddOcr(show_ad=False)

OUTPUT_DIR = "generated_audio"
os.makedirs(OUTPUT_DIR, exist_ok=True)


class TTSRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)
    voice: str = Field(default="Karan", description="Voice name, e.g. Karan, Madhur, Swara")
    language: str = Field(default="Hindi", description="Language dropdown option")


def cleanup_file(path: str):
    if os.path.exists(path):
        os.remove(path)


async def solve_captcha(page) -> str:
    """Screenshots the CAPTCHA image and extracts digits using ddddocr."""
    # Update this selector if Speechma changes its CAPTCHA element (img or canvas)
    captcha_el = page.locator("img[src*='captcha'], canvas[id*='captcha'], img[alt*='captcha']").first
    img_bytes = await captcha_el.screenshot()
    raw_text = ocr.classification(img_bytes)
    digits = "".join(re.findall(r"\d", raw_text))
    return digits


async def generate_speechma_audio(text: str, voice: str, language: str) -> str:
    file_path = os.path.join(OUTPUT_DIR, f"{uuid.uuid4().hex}.mp3")

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(accept_downloads=True)
        page = await context.new_page()

        try:
            await page.goto("https://speechma.com", wait_until="networkidle", timeout=60000)

            # 1. Fill TTS Input Text
            textarea = page.locator("textarea").first
            await textarea.fill(text)

            # 2. Select Language & Voice
            # Filter by searching the voice name directly in the Voice Selection search box
            search_box = page.get_by_placeholder("Search...")
            if await search_box.count() > 0:
                await search_box.fill(voice)
                await asyncio.sleep(0.5)

            voice_card = page.get_by_text(voice, exact=True).first
            await voice_card.click()

            # 3. Solve CAPTCHA and Submit (with up to 3 retries)
            submitted = False
            for attempt in range(3):
                code = await solve_captcha(page)
                if len(code) == 5:
                    # Locate the CAPTCHA input box next to the image/refresh button
                    captcha_input = page.locator("input[placeholder*='captcha' i], input[name*='captcha' i], input[maxlength='5']").first
                    await captcha_input.fill(code)

                    generate_btn = page.get_by_role("button", name=re.compile(r"Generate", re.I))
                    await generate_btn.click()

                    # Brief pause to check if CAPTCHA was rejected
                    await asyncio.sleep(2)
                    if await page.get_by_text(re.compile(r"invalid captcha|incorrect", re.I)).count() == 0:
                        submitted = True
                        break

                # Refresh CAPTCHA and retry
                refresh_btn = page.locator("button[title*='refresh' i], button:has(svg.fa-sync), button:has(svg.fa-rotate)").first
                if await refresh_btn.count() > 0:
                    await refresh_btn.click()
                    await asyncio.sleep(1)

            if not submitted:
                raise RuntimeError("Failed to solve CAPTCHA after 3 attempts.")

            # 4. Wait for generation to finish (up to 4 minutes for slower languages)
            audio_el = page.locator("audio").first
            await audio_el.wait_for(state="attached", timeout=240_000)

            # 5. Download the generated audio file
            # Method A: Trigger the download button inside the generated audio panel
            download_btn = page.locator("a[download], button[title*='Download' i]").first
            if await download_btn.count() > 0:
                async with page.expect_download(timeout=30_000) as download_info:
                    await download_btn.click()
                download = await download_info.value
                await download.save_as(file_path)
            else:
                # Method B: Fallback — fetch audio directly from the <audio src="...">
                audio_src = await audio_el.get_attribute("src")
                if not audio_src:
                    raise RuntimeError("Audio element found, but no src URL available.")
                response = await page.request.get(audio_src)
                with open(file_path, "wb") as f:
                    f.write(await response.body())

            return file_path

        except PlaywrightTimeout:
            raise RuntimeError("Timed out waiting for Speechma to generate audio.")
        finally:
            await browser.close()


@app.post("/tts")
async def create_tts(req: TTSRequest, background_tasks: BackgroundTasks):
    try:
        file_path = await generate_speechma_audio(req.text, req.voice, req.language)
        background_tasks.add_task(cleanup_file, file_path)
        return FileResponse(
            path=file_path,
            media_type="audio/mpeg",
            filename=f"{req.voice.lower()}_output.mp3",
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))