r"""Film a tutorial against a running demo instance. Run from the Django project:

    uv run --with imageio-ffmpeg python -m bloomerp.docs_generator.tutorials.generate_video \
        bloomerp/tutorials/use-quick-search.yaml quick-search.mp4 \
        --base-url http://localhost:8000 --login --value find-pages='>Todos'

Run with --interactive for guided setup and field values, or set --fps 30 for a
30-frame-per-second recording (default 60).

Use the project's Playwright environment with Chromium installed. Use --storage-state
instead of interactive sign-in for repeatable headless runs. Actions run on the site.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
from getpass import getpass
from operator import attrgetter
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote, urljoin, urlsplit

import requests
import yaml
from bs4 import BeautifulSoup
from django.urls import reverse
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from playwright.sync_api import Locator, Page, Route, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

if TYPE_CHECKING:
    from .sync_tutorials import StepDefinition

SIZE = (1280, 720)
SCREEN = (1152, 582)
TITLE_BAR_HEIGHT = 30
DEFAULT_TYPING_SOUND = Path(__file__).with_name("typing.mp3")
DEFAULT_CLICK_SOUND = Path(__file__).with_name("click.mp3")
DEFAULT_FPS = 60
DEFAULT_LOGO = (
    Path(__file__).resolve().parents[2]
    / "static/bloomerp/img/bloomerp-background-trans.png"
)


def select_voice(model: str, voice: str | None, interactive: bool) -> tuple[str, bool]:
    """Resolve a narration voice and style-instruction support against the selected OpenRouter model before filming."""
    response = requests.get(
        f"https://openrouter.ai/api/v1/audio/speech/models/{quote(model, safe='/')}",
        timeout=(5, 15),
    )
    response.raise_for_status()
    speech = next(
        item
        for item in response.json()["output_modalities"]
        if item["type"] == "speech"
    )
    supports_style = "instructions" in speech["supported_parameters"]
    voices = speech["supported_parameters"].get("voice", {}).get("values", [])
    if interactive and voice is None:
        print(f"\nVoices for {model}")
        for index, name in enumerate(voices, start=1):
            print(f"{index}. {name}")
        while True:
            choice = input(
                "Choose a voice by number or name: " if voices else "Voice name: "
            ).strip()
            if voices and choice.isdecimal() and 1 <= int(choice) <= len(voices):
                return voices[int(choice) - 1], supports_style
            if choice and (not voices or choice in voices):
                return choice, supports_style
            print("Choose a listed voice." if voices else "Enter a voice name.")
    if voice is None and "alloy" in voices:
        return "alloy", supports_style
    if voice and (not voices or voice in voices):
        return voice, supports_style
    choices = ", ".join(voices) or "a voice supported by the model"
    raise ValueError(f"Select --voice for {model} from {choices}")


class Narration:
    """Build a frame-aligned mono speech track from the filmed captions."""

    def __init__(
        self,
        path: Path,
        ffmpeg: str,
        api_key: str,
        model: str,
        voice: str,
        fps: int = DEFAULT_FPS,
        supports_style: bool = False,
    ) -> None:
        """Keep speech configuration and the temporary audio destination for this render."""
        self.path = path
        self.ffmpeg = ffmpeg
        self.api_key = api_key
        self.model = model
        self.voice = voice
        self.fps = fps
        self.supports_style = supports_style

        self.response_format = "wav" if model.startswith("google/gemini-") else "mp3"

    def _post_speech(self, caption: str, audio_format: str) -> requests.Response:
        """Retry a timed-out speech request once without replaying the tutorial action."""
        payload = {
            "model": self.model,
            "voice": self.voice,
            "input": caption,
            "response_format": audio_format,
        }

        if self.supports_style:
            payload["instructions"] = (
                "Speak in a warm, conversational tone, as if guiding a colleague. "
                "Keep the same natural accent, pronunciation and vocal character throughout the tutorial."
            )

        def post(read_timeout: int) -> requests.Response:
            """Send this clip with a fixed connect timeout and the given read timeout."""
            return requests.post(
                "https://openrouter.ai/api/v1/audio/speech",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=payload,
                timeout=(10, read_timeout),
            )

        try:
            return post(90)
        except requests.Timeout:
            print(
                "OpenRouter speech timed out. Retrying this clip with a 180-second read timeout.",
                flush=True,
            )
        try:
            return post(180)
        except requests.Timeout as exc:
            raise RuntimeError(
                f"OpenRouter speech timed out on both attempts for {self.model!r} ({self.voice!r})."
            ) from exc

    def request_speech(self, caption: str) -> bytes:
        """Request speech, switching to WAV when the provider explicitly requires it."""
        for audio_format in dict.fromkeys((self.response_format, "wav")):
            response = self._post_speech(caption, audio_format)
            if response.ok:
                self.response_format = audio_format
                return response.content
            try:
                response.raise_for_status()
            except requests.HTTPError as exc:
                try:
                    payload = response.json()
                except ValueError:
                    payload = {}
                error = payload.get("error") if isinstance(payload, dict) else None
                message = error.get("message") if isinstance(error, dict) else None
                detail = str(message or response.reason).replace(
                    self.api_key, "[redacted]"
                )
                if (
                    response.status_code == 400
                    and audio_format == "mp3"
                    and "response_format" in detail
                    and "wav" in detail.lower()
                ):
                    continue
                raise RuntimeError(
                    f"OpenRouter speech request for {self.model!r} ({self.voice!r}) "
                    f"failed with HTTP {response.status_code}: {detail[:500]}"
                ) from exc
        raise RuntimeError("No compatible speech response format")

    def record(self, caption: str, frame: int) -> float:
        """Synthesize one caption at its video offset and return its duration in seconds."""
        spoken_text = re.sub(r"\bTodo['’]s\b", "to-dos", caption)
        spoken_text = re.sub(r"\bTodo\b", "to-do", spoken_text)
        audio = self.request_speech(spoken_text)
        samples = subprocess.run(
            [
                self.ffmpeg,
                "-v",
                "error",
                "-f",
                self.response_format,
                "-i",
                "pipe:0",
                "-af",
                "atempo=1.1",
                "-ac",
                "1",
                "-ar",
                "48000",
                "-f",
                "s16le",
                "pipe:1",
            ],
            input=audio,
            stdout=subprocess.PIPE,
            check=True,
        ).stdout
        if not samples:
            raise ValueError("OpenRouter returned an empty speech clip")
        with self.path.open("r+b" if self.path.exists() else "w+b") as track:
            track.seek(round(frame * 48000 / self.fps) * 2)
            track.write(samples)
        return len(samples) / 96000


class Camera:
    """Compose the live browser, caption and cursor onto each video frame."""

    def __init__(
        self,
        encoder: subprocess.Popen[bytes],
        viewport: tuple[int, int],
        fps: int = DEFAULT_FPS,
        header: bool = True,
    ) -> None:
        """Prepare the reusable gradient, rounded window mask and caption font."""
        self.fps = fps
        self.encoder = encoder
        self.viewport = viewport
        self.header = header
        self.frames = 0
        self.drawer_opener: tuple[str, str, Locator] | None = None
        self.rows_before_create: list[str] | None = None
        self.cues: list[tuple[str, int, int]] = []
        gradient = Image.new("RGB", (160, 90))
        for y in range(90):
            for x in range(160):
                light = math.exp(-(((x - 116) / 86) ** 2) - ((y + 6) / 65) ** 2)
                gradient.putpixel(
                    (x, y),
                    (
                        int(153 + 74 * light),
                        int(179 + 59 * light),
                        int(246 + 9 * light),
                    ),
                )
        self.background = gradient.resize(SIZE, Image.Resampling.BICUBIC)
        with Image.open(DEFAULT_LOGO) as source:
            mark = source.convert("RGBA")
        mark.thumbnail((132, 46), Image.Resampling.LANCZOS)
        self.background.paste(mark, (34, 41 - mark.height // 2), mark)
        shadow = Image.new("L", SIZE)
        ImageDraw.Draw(shadow).rounded_rectangle(
            (63, 86, 1217, 699), radius=13, fill=110
        )
        self.background.paste(
            "#172653", (0, 0, *SIZE), shadow.filter(ImageFilter.GaussianBlur(10))
        )
        chrome = ImageDraw.Draw(self.background)
        chrome.rounded_rectangle(
            (63, 81, 1216, 694), radius=12, fill="#202024", outline="#38383c"
        )
        for x, color in zip((80, 95, 110), ("#ff6058", "#ffbd2e", "#28c840")):
            chrome.ellipse((x - 4, 97 - 4, x + 4, 97 + 4), fill=color)
        for x, direction in ((139, -1), (161, 1)):
            chrome.line(
                ((x, 92), (x + 4 * direction, 97), (x, 102)), fill="#b9b9be", width=2
            )
        self.tab_font = ImageFont.load_default(size=13)
        self.mask = Image.new("L", SCREEN)
        ImageDraw.Draw(self.mask).rounded_rectangle(
            (0, 0, SCREEN[0] - 1, SCREEN[1] - 1), 14, fill=255
        )
        ImageDraw.Draw(self.mask).rectangle((0, 0, SCREEN[0] - 1, 15), fill=255)
        self.font = ImageFont.load_default(size=21)
        self.pointer = (viewport[0] * 0.56, viewport[1] * 0.58)
        # Render the cursor at high resolution to retain its outline on light and dark UI.
        sprite = Image.new("RGBA", (96, 128))
        outline = [(1, 1), (2, 26), (8, 20), (13, 30), (18, 27), (13, 18), (23, 18)]
        ImageDraw.Draw(sprite).polygon(
            [(4 * x + 2, 4 * y + 2) for x, y in outline],
            fill="#fafafa",
            outline="#181621",
            width=8,
        )
        self.cursor = sprite.resize((24, 32), Image.Resampling.LANCZOS)

    def title_card(self, title: str, seconds: float) -> None:
        """Show the supplied logo and tutorial title centered together on white in DM Sans."""
        card = Image.new("RGB", SIZE, "white")
        with Image.open(DEFAULT_LOGO) as source:
            mark = source.convert("RGBA")
        mark.thumbnail((430, 170), Image.Resampling.LANCZOS)
        font = ImageFont.truetype(
            str(Path(__file__).with_name("DMSans_18pt-SemiBold.ttf")), size=46
        )
        draw = ImageDraw.Draw(card)
        lines = textwrap.fill(title, 40)
        _, top, _, bottom = draw.multiline_textbbox((0, 0), lines, font=font)
        y = (SIZE[1] - mark.height - 42 - bottom + top) // 2
        card.paste(mark, ((SIZE[0] - mark.width) // 2, y), mark)
        draw.multiline_text(
            (SIZE[0] // 2, y + mark.height + 42),
            lines,
            anchor="ma",
            font=font,
            fill="#192031",
            align="center",
        )
        assert self.encoder.stdin is not None
        pixels = card.tobytes()
        count = round(seconds * self.fps)
        for _ in range(count):
            self.encoder.stdin.write(pixels)
        self.frames += count

    def introduction(
        self, page: Page, description: str, narration: Narration | None
    ) -> None:
        """Read the tutorial description over the opening page or type it over a blurred capture."""
        text = " ".join(
            BeautifulSoup(description, "html.parser").get_text(" ", strip=True).split()
        )
        if not text:
            return
        if narration:
            self.film(page, "", None, narration.record(text, self.frames) + 0.3)
            return

        with Image.open(io.BytesIO(page.screenshot())) as shot:
            blurred = (
                shot.convert("RGB").resize(SCREEN).filter(ImageFilter.GaussianBlur(12))
            )
        base = self.background.copy()
        base.paste(
            Image.blend(blurred, Image.new("RGB", SCREEN, "#101320"), 0.72),
            (64, 82 + TITLE_BAR_HEIGHT),
            self.mask,
        )
        font = ImageFont.load_default(size=30)
        lines = textwrap.wrap(text, width=52)
        assert self.encoder.stdin is not None
        for start in range(0, len(lines), 8):
            block = "\n".join(lines[start : start + 8])
            y = (SCREEN[1] - len(block.splitlines()) * 42) // 2 + 82 + TITLE_BAR_HEIGHT
            count = max(1, round(len(block) * self.fps / 30))
            for index in range(1, len(block) + 1):
                repeats = index * count // len(block) - (index - 1) * count // len(
                    block
                )
                if not repeats:
                    continue
                frame = base.copy()
                ImageDraw.Draw(frame).multiline_text(
                    (142, y),
                    block[:index],
                    font=font,
                    fill="white",
                    spacing=10,
                )
                pixels = frame.tobytes()
                for _ in range(repeats):
                    self.encoder.stdin.write(pixels)
            self.cues.append(("typing", self.frames, count))
            self.frames += count
            for _ in range(self.fps):
                self.encoder.stdin.write(pixels)
            self.frames += self.fps

    def film(
        self,
        page: Page,
        caption: str,
        target: Locator | None,
        seconds: float,
        *,
        click: bool = False,
    ) -> None:
        """Capture live UI updates with the entire viewport visible as the cursor moves."""
        box = target.bounding_box() if target is not None else None
        width, height = self.viewport
        backdrop = self.background.copy()
        draw = ImageDraw.Draw(backdrop)
        tab_title = textwrap.shorten(
            page.title() or "BloomERP", width=36, placeholder="…"
        )
        tab_right = 211 + round(draw.textlength(tab_title, font=self.tab_font))
        draw.rounded_rectangle((178, 85, tab_right, 109), radius=6, fill="#39393e")
        draw.text((191, 97), tab_title, font=self.tab_font, anchor="lm", fill="#f3f3f4")
        draw.line((tab_right + 13, 97, tab_right + 23, 97), fill="#c6c6ca", width=1)
        draw.line((tab_right + 18, 92, tab_right + 18, 102), fill="#c6c6ca", width=1)
        if self.header and caption:
            lines = textwrap.fill(caption, width=76)
            bounds = draw.multiline_textbbox((0, 0), lines, font=self.font, spacing=2)
            cx, cy = (SIZE[0] + 150) / 2, 41
            rx, ry = (bounds[2] - bounds[0]) / 2 + 20, (bounds[3] - bounds[1]) / 2 + 9
            draw.rounded_rectangle(
                (cx - rx, cy - ry, cx + rx, cy + ry), radius=ry, fill="#f4f7ff"
            )
            draw.multiline_text(
                (cx, cy),
                lines,
                font=self.font,
                anchor="mm",
                align="center",
                fill="#30203c",
                spacing=2,
            )
        assert self.encoder.stdin is not None
        destination = (
            (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            if box
            else self.pointer
        )
        for frame in range(max(1, round(seconds * self.fps))):
            t = min(1.0, frame / (self.fps * 0.55))
            eased = t * t * (3 - 2 * t)
            mouse_x, mouse_y = (
                a + (b - a) * eased for a, b in zip(self.pointer, destination)
            )
            moving = self.pointer != destination and frame <= math.ceil(self.fps * 0.55)
            if frame == 0 or moving:
                page.mouse.move(mouse_x, mouse_y)
            shot = Image.open(
                io.BytesIO(page.screenshot(type="jpeg", quality=90, caret="initial"))
            ).convert("RGB")
            screen = shot.resize(SCREEN, Image.Resampling.LANCZOS)
            px = mouse_x * SCREEN[0] / width
            py = mouse_y * SCREEN[1] / height
            if click and box and seconds - frame / self.fps <= 0.32:
                radius = 8 + 30 * (0.32 - seconds + frame / self.fps)
                ImageDraw.Draw(screen).ellipse(
                    (px - radius, py - radius, px + radius, py + radius),
                    outline="#4355ed",
                    width=3,
                )
            screen.paste(self.cursor, (round(px), round(py)), self.cursor)
            backdrop.paste(screen, (64, 82 + TITLE_BAR_HEIGHT), self.mask)
            self.encoder.stdin.write(backdrop.tobytes())
        self.frames += max(1, round(seconds * self.fps))
        self.pointer = destination

    def type_value(self, page: Page, caption: str, target: Locator, value: str) -> None:
        """Film each keystroke in text fields and show the final selection in native pickers."""
        target.scroll_into_view_if_needed()
        target.focus()
        self.film(page, caption, target, 0.6)
        field_type = (target.get_attribute("type") or "text").lower()
        if field_type in {
            "date",
            "datetime-local",
            "month",
            "time",
            "week",
            "range",
            "color",
            "number",
        }:
            target.fill(value)
        else:
            target.fill("")
            start = self.frames
            for character in value:
                target.press_sequentially(character)
                self.film(page, caption, target, 0.10)
            if value:
                self.cues.append(("typing", start, self.frames - start))
        self.film(page, caption, target, 0.45)


def prompt_tutorial_inputs(
    steps: list[StepDefinition], values: dict[str, str]
) -> set[str]:
    """Collect declared field values in the terminal before launching the browser."""
    prompted = set()
    for step in sorted(steps, key=attrgetter("sequence")):
        interaction = step.interaction
        fields = interaction.get("highlights", [])
        focus = (
            interaction.get("advance_highlight_id")
            or interaction.get("tooltip_highlight_id")
            or next((field["id"] for field in fields), None)
        )
        actions = interaction.get("before", []) + interaction.get("after", [])
        scripted = set()
        for action in actions:
            if action["kind"] == "fill":
                label = next(
                    (
                        field["label"]
                        for field in fields
                        if field["id"] == action.get("highlight_id")
                        or field["selector"] == action.get("selector")
                    ),
                    step.name,
                )
                answer = input(f"{step.name} — {label} [{action['value']}]: ")
                if answer:
                    action["value"] = answer
                scripted.add(action.get("highlight_id") or action["selector"])
        if step.advance_mode not in {"manual", "input"}:
            continue
        for field in fields:
            selector = field["selector"]
            primary = field["id"] == focus
            key = step.key if primary else f"{step.key}.{field['id']}"
            if key in values or selector in scripted or field["id"] in scripted:
                if primary:
                    prompted.add(step.key)
                continue
            if not (primary and step.advance_mode == "input") and not re.search(
                r"(?:^|[ >])(?:input|textarea)(?:\[|$)|\[contenteditable", selector
            ):
                continue
            if primary:
                prompted.add(step.key)
            required = primary and step.advance_mode == "input"
            hint = "required" if required else "Enter to keep current value"
            print(" ".join(BeautifulSoup(step.text, "html.parser").stripped_strings))
            while True:
                answer = input(
                    f"{step.name} — {field.get('label') or field['id']} ({hint}): "
                )
                if answer:
                    values[key] = answer
                if answer or not required:
                    break
    return prompted


def film_step(
    page: Page,
    camera: Camera,
    step: StepDefinition,
    value: str | None,
    narration: Narration | None = None,
    interactive: bool = False,
    field_values: dict[str, str] | None = None,
) -> Page:
    """Film a step and return the active page, following native new-tab links."""
    interaction = step.interaction
    highlights = {
        item["id"]: item["selector"] for item in interaction.get("highlights", [])
    }
    advance = highlights.get(interaction.get("advance_highlight_id"))
    focus = (
        advance
        or highlights.get(interaction.get("tooltip_highlight_id"))
        or next(iter(highlights.values()), None)
    )
    target = page.locator(focus).first if focus else None
    if (
        focus
        and camera.rows_before_create is not None
        and "[data-dataview-record]" in focus
    ):
        # Constrain the action to the row that appeared after the create form saved.
        exclusions = "".join(
            f":not([data-object-id={json.dumps(pk)}])"
            for pk in camera.rows_before_create
        )
        target = page.locator(
            focus.replace(
                "[data-dataview-record]", "[data-dataview-record]" + exclusions
            )
        )
    text = " ".join(BeautifulSoup(step.text, "html.parser").stripped_strings)
    sentence = text.partition(". ")[0].rstrip(".") + "." if text else ""
    caption = sentence if 0 < len(sentence) <= 135 else step.name

    def run_actions(phase: str) -> None:
        """Apply the tutorial player's declared wait, click, fill and select operations."""
        for action in interaction.get(phase, []):
            selector = highlights.get(action.get("highlight_id")) or action["selector"]
            control = page.locator(selector).first
            kind = action["kind"]
            if kind == "wait":
                control.wait_for(state="visible")
            elif kind == "click":
                control.scroll_into_view_if_needed()
                camera.film(page, caption, control, 0.8, click=True)
                control.click()
                camera.cues.append(
                    ("click", camera.frames, max(1, round(camera.fps / 3)))
                )
            elif kind == "fill":
                camera.type_value(page, caption, control, action["value"])
            elif kind == "select":
                if any(
                    option.get_attribute("value") == action["value"]
                    for option in control.locator("option").all()
                ):
                    control.select_option(value=action["value"])
                else:
                    control.select_option(label=action["value"])
            else:
                raise ValueError(f"Unknown tutorial action {kind!r}")

    run_actions("before")
    if target is not None:
        if step.is_optional:
            try:
                target.wait_for(state="visible", timeout=2000)
            except PlaywrightTimeoutError:
                return page
        target.scroll_into_view_if_needed()
    if (
        interactive
        and value is None
        and target is not None
        and step.advance_mode in {"manual", "input"}
    ):
        editable = target.evaluate(
            """el => el.isContentEditable || (
                (el.matches('textarea') || (el instanceof HTMLInputElement &&
                 ['text', 'email', 'number', 'url', 'tel', 'search', 'date',
                  'datetime-local', 'month', 'time', 'week', 'color'].includes(el.type)))
                && !el.matches(':disabled, [readonly]'))"""
        )
        if editable or step.advance_mode == "input":
            required = step.advance_mode == "input" or target.evaluate(
                "el => !!el.validity?.valueMissing"
            )
            label = (
                next(
                    (
                        item.get("label")
                        for item in interaction.get("highlights", [])
                        if item["selector"] == focus
                    ),
                    None,
                )
                or step.name
            )
            print(f"\n{step.name} ({step.key})\n{text}")
            hint = "required" if required else "Enter to keep current value"
            while True:
                answer = input(f"{label} ({hint}): ")
                if answer or not required:
                    value = answer or None
                    break
    speech_seconds = (
        narration.record(text or step.name, camera.frames) if narration else 0.0
    )
    camera.film(
        page,
        caption,
        target,
        max(2.0, len(caption.split()) / 3.2, speech_seconds),
        click=step.advance_mode in {"click", "dblclick", "navigation"},
    )
    if value is not None or step.advance_mode == "input":
        if target is None or value is None:
            raise ValueError(
                f"Supply --value '{step.key}=example' for the input demonstration"
            )
        camera.type_value(page, caption, target, value)
    if field_values:
        for field_id, selector in highlights.items():
            key = f"{step.key}.{field_id}"
            if key in field_values:
                camera.type_value(
                    page, caption, page.locator(selector).first, field_values[key]
                )
    if value is None and step.advance_mode in {"click", "dblclick", "navigation"}:
        if target is None:
            raise ValueError("This interaction needs an explicit target")
        # A page refresh during the shot can discard a drawer's transient HTML.
        # Restore only the read-only opener, before issuing the intended click once.
        if camera.drawer_opener and focus:
            drawer_url, drawer_id, opener = camera.drawer_opener
            if (
                page.url == drawer_url
                and focus.startswith(f"#{drawer_id} ")
                and not target.is_visible()
                and opener.is_visible()
            ):
                opener.click()
                target.wait_for(state="visible")
        drawer_id = target.get_attribute("bloomerp-open-drawer")
        if drawer_id and target.get_attribute("hx-get"):
            camera.drawer_opener = (page.url, drawer_id, target)
        create_form = target.locator(
            'xpath=ancestor::*[@data-modal-instance-of="create-object-modal"][1]'
        )
        submitting = (
            target.get_attribute("id") == "object-crud-container-save-button"
            and create_form.count() > 0
        )
        if submitting:
            camera.rows_before_create = [
                row.get_attribute("data-object-id") or ""
                for row in page.locator("[data-dataview-record][data-object-id]").all()
            ]
        camera.cues.append(("click", camera.frames, max(1, round(camera.fps / 3))))
        if step.advance_mode == "dblclick":
            camera.cues.append(
                (
                    "click",
                    camera.frames + round(camera.fps / 8),
                    max(1, round(camera.fps / 3)),
                )
            )
            target.dblclick()
        elif target.get_attribute("target") == "_blank":
            with page.expect_popup() as popup:
                target.click()
            page = popup.value
            page.wait_for_load_state("domcontentloaded")
            camera.rows_before_create = None
        else:
            target.click()
        if submitting:
            create_form.wait_for(state="hidden")
    if step.advance_delay_ms:
        page.wait_for_timeout(step.advance_delay_ms)
    camera.film(page, caption, None, 1.0)
    run_actions("after")
    return page


def add_action_sounds(
    video: Path,
    ffmpeg: str,
    camera: Camera,
    sounds: dict[str, Path],
    narration: Narration | None = None,
) -> Path:
    """Place trimmed action clips at their recorded frame offsets and copy the video stream."""
    rate = 48000
    sample_bytes = 2
    track = bytearray(round(camera.frames * rate / camera.fps) * sample_bytes)
    clips: dict[str, bytes] = {}
    for kind, start, frames in camera.cues:
        if kind not in sounds:
            continue
        if kind not in clips:
            decoded = subprocess.run(
                [
                    ffmpeg,
                    "-v",
                    "error",
                    "-i",
                    str(sounds[kind]),
                    "-af",
                    "silenceremove=start_periods=1:start_threshold=-48dB,volume=0.65",
                    "-ac",
                    "1",
                    "-ar",
                    str(rate),
                    "-f",
                    "s16le",
                    "-",
                ],
                check=True,
                stdout=subprocess.PIPE,
            ).stdout
            if not decoded:
                raise ValueError(f"No audible samples in {sounds[kind]}")
            clips[kind] = decoded
        clip = clips[kind]
        offset = round(start * rate / camera.fps) * sample_bytes
        length = min(
            len(track) - offset, round(frames * rate / camera.fps) * sample_bytes
        )
        if length <= 0:
            continue
        if kind == "click":
            length = min(length, len(clip))
        track[offset : offset + length] = (clip * math.ceil(length / len(clip)))[
            :length
        ]
    music = sounds.get("music")
    has_voice = narration is not None and narration.path.exists()
    if not clips and not music and not has_voice:
        return video
    audio_args = []
    filters = []
    streams = ["[1:a]"]
    if narration and has_voice:
        audio_args.extend(
            ["-f", "s16le", "-ac", "1", "-ar", str(rate), "-i", str(narration.path)]
        )
        streams.append("[2:a]")
    if music:
        duration = camera.frames / camera.fps
        audio_args.extend(["-stream_loop", "-1", "-i", str(music)])
        filters.append(
            f"[{len(streams) + 1}:a]loudnorm=I=-29:TP=-6:LRA=8,atrim=duration={duration},"
            f"afade=t=in:d=0.5,afade=t=out:st={max(0, duration - 1.2)}:d=1.2[bed]"
        )
        streams.append("[bed]")
    if len(streams) > 1:
        filters.append(
            f"{''.join(streams)}amix=inputs={len(streams)}:duration=first:normalize=0[audio]"
        )
        audio_args.extend(["-filter_complex", ";".join(filters), "-map", "[audio]"])
    else:
        audio_args.extend(["-map", "1:a:0"])
    mixed = video.with_name("tutorial-with-sound.mp4")
    subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-i",
            str(video),
            "-f",
            "s16le",
            "-ac",
            "1",
            "-ar",
            str(rate),
            "-i",
            "-",
            *audio_args,
            "-map",
            "0:v:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(mixed),
        ],
        input=track,
        check=True,
    )
    return mixed


def generate_tutorial_video(
    source: Path,
    output: Path,
    *,
    base_url: str,
    storage_state: Path | None = None,
    login: bool = False,
    values: dict[str, str] | None = None,
    revision: int | None = None,
    background_music: Path | None = None,
    title: bool = True,
    header: bool = True,
    zoom: bool = True,
    zoom_factor: float = 1.0,
    page_scale: float = 1.0,
    introduction: bool = True,
    generate_voice: bool = False,
    voice_model: str = "",
    voice: str | None = None,
    fps: int = DEFAULT_FPS,
    interactive: bool = False,
) -> Path:
    """Render a YAML revision against a demo site and atomically publish its MP4 with optional action sounds."""
    from bloomerp.models.tutorial.tutorial import TUTORIAL_YAML_VERSION

    from .sync_tutorials import TutorialDocument, TutorialYamlLoader

    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip() if generate_voice else ""
    supports_style = False
    if generate_voice:
        if not (api_key and voice_model.strip()):
            raise ValueError(
                "--generate-voice requires OPENROUTER_API_KEY and --voice-model"
            )
        voice, supports_style = select_voice(voice_model, voice, interactive)
    if type(fps) is not int or fps < 1:
        raise ValueError("fps must be a positive integer")
    if zoom:
        page_scale *= zoom_factor
    if not 0.25 <= page_scale <= 5.0:
        raise ValueError("page_scale must be between 0.25 and 5.0")
    # Lay out more CSS pixels at smaller scales, as desktop browser zoom does.
    viewport = (round(SCREEN[0] / page_scale), round(SCREEN[1] / page_scale))
    document = TutorialDocument.model_validate(
        yaml.load(source.read_text(), Loader=TutorialYamlLoader)
    )
    if document.schema_version != TUTORIAL_YAML_VERSION:
        raise ValueError(f"Unsupported tutorial schema {document.schema_version}")
    revisions = [
        item
        for item in document.tutorial.revisions
        if revision is None or item.number == revision
    ]
    if not revisions:
        raise ValueError("No matching tutorial revision")
    tour = max(revisions, key=attrgetter("number"))
    if not tour.steps:
        raise ValueError("This revision has no steps")
    values = dict(values or {})
    prompted = prompt_tutorial_inputs(tour.steps, values) if interactive else set()
    unknown = values.keys() - {
        identifier
        for step in tour.steps
        for identifier in [
            step.key,
            *(
                f"{step.key}.{field['id']}"
                for field in step.interaction.get("highlights", [])
            ),
        ]
    }
    if unknown:
        print(
            f"Ignoring values outside this tutorial revision: {', '.join(sorted(unknown))}"
        )
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        try:
            from imageio_ffmpeg import get_ffmpeg_exe
        except ImportError as exc:
            raise RuntimeError(
                "Install FFmpeg or run with uv run --with imageio-ffmpeg"
            ) from exc
        ffmpeg = get_ffmpeg_exe()
    sounds = {
        kind: path
        for kind, path in (
            ("typing", DEFAULT_TYPING_SOUND),
            ("click", DEFAULT_CLICK_SOUND),
            ("music", background_music),
        )
        if path is not None
    }
    for path in sounds.values():
        if not path.is_file():
            raise FileNotFoundError(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(dir=output.parent) as work,
        sync_playwright() as pw,
    ):
        narration = (
            Narration(
                Path(work) / "voice.pcm",
                ffmpeg,
                api_key,
                voice_model,
                voice,
                fps,
                supports_style,
            )
            if generate_voice and voice
            else None
        )
        browser = pw.chromium.launch(headless=not login)
        context = browser.new_context(
            viewport={"width": viewport[0], "height": viewport[1]},
            device_scale_factor=page_scale,
            storage_state=storage_state,
        )

        def skip_dev_reload(route: Route) -> None:
            """Keep Django's development refresh listener out of the recording browser."""
            route.fulfill(status=200, content_type="application/javascript", body="")

        context.route("**/django-browser-reload/reload-listener*.js*", skip_dev_reload)
        site = urlsplit(base_url)
        context.grant_permissions(
            ["clipboard-write"], origin=f"{site.scheme}://{site.netloc}"
        )
        page = context.new_page()
        page.set_default_timeout(10000)
        if login:
            page.goto(base_url)
            form = page.locator(
                'form:has(input[name="username"]):has(input[name="password"])'
            )
            if interactive and urlsplit(page.url)[:2] == site[:2] and form.count() == 1:
                username = input(
                    f"Username or email for {site.netloc} (Enter for browser sign-in): "
                ).strip()
                if username:
                    form.locator('[name="username"]').fill(username)
                    form.locator('[name="password"]').fill(getpass("Password: "))
                    form.locator('[type="submit"]').click()
                    if form.is_visible():
                        raise ValueError(
                            "Demo sign-in failed. Check the username and password."
                        )
                else:
                    input("Sign in in Chromium, then press Enter here: ")
            else:
                input("Finish demo sign-in in Chromium, then press Enter here: ")
        video = Path(work) / "tutorial.mp4"
        command = [
            ffmpeg,
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            "1280x720",
            "-r",
            str(fps),
            "-i",
            "-",
            "-an",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-preset",
            "veryfast",
            "-crf",
            "19",
            "-movflags",
            "+faststart",
            str(video),
        ]
        with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
            camera = Camera(encoder, viewport, fps, header)
            try:
                if title:
                    camera.title_card(document.tutorial.name, 2.2)
                for index, step in enumerate(
                    sorted(tour.steps, key=attrgetter("sequence"))
                ):
                    route = step.destination_route or (
                        tour.trigger_route if index == 0 else ""
                    )
                    if route or (index == 0):
                        url = urljoin(
                            base_url,
                            reverse(route, kwargs=step.destination_kwargs)
                            if route
                            else "/",
                        )
                        if urlsplit(page.url).path != urlsplit(url).path or index == 0:
                            response = page.goto(url)
                            if response and not response.ok:
                                raise ValueError(
                                    f"Demo page returned HTTP {response.status}"
                                )
                            if urlsplit(page.url).path != urlsplit(url).path:
                                raise ValueError(
                                    "Demo redirected to another page. Check sign-in and access."
                                )
                    if index == 0 and introduction:
                        camera.introduction(
                            page, document.tutorial.description, narration
                        )
                    try:
                        page = film_step(
                            page,
                            camera,
                            step,
                            values.get(step.key),
                            narration,
                            interactive and step.key not in prompted,
                            values,
                        )
                    except Exception as exc:
                        raise RuntimeError(
                            f"Step {step.sequence} ({step.key}): {exc}"
                        ) from exc
                if title:
                    camera.title_card(document.tutorial.name, 1.8)
            finally:
                assert encoder.stdin is not None
                encoder.stdin.close()
            if encoder.wait() != 0:
                raise RuntimeError("FFmpeg could not finish the MP4")
        if sounds or narration:
            video = add_action_sounds(video, ffmpeg, camera, sounds, narration)
        video.replace(output)
    return output


def prompt_sound(label: str, default: Path | None) -> Path | None:
    """Choose a bundled sound, a local audio file, or silence from the console."""
    while True:
        choice = input(
            f"{label} [{default.name if default else 'none'}] (Enter, browse, none, or path): "
        ).strip()
        if not choice:
            return default
        if choice.lower() == "none":
            return None
        if choice.lower() == "browse":
            if sys.platform == "darwin":
                picked = subprocess.run(
                    [
                        "osascript",
                        "-e",
                        'POSIX path of (choose file with prompt "Choose an audio file")',
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                choice = picked.stdout.strip()
                if picked.returncode and "-128" not in picked.stderr:
                    print("File picker unavailable. Enter the file path.")
            else:
                try:
                    import tkinter
                    from tkinter import filedialog

                    root = tkinter.Tk()
                    try:
                        root.withdraw()
                        choice = filedialog.askopenfilename(title=label, parent=root)
                    finally:
                        root.destroy()
                except (ImportError, RuntimeError, OSError):
                    print("File picker unavailable. Enter the file path.")
                    continue
                except tkinter.TclError:
                    print("File picker unavailable. Enter the file path.")
                    continue
            if not choice:
                continue
        path = Path(choice).expanduser()
        if path.is_file():
            return path
        print("File not found.")


def prompt_toggle(label: str, default: bool) -> bool:
    """Read a yes/no recording option, accepting Enter for the displayed default."""
    while True:
        answer = input(f"{label} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
        if not answer:
            return default
        if answer in {"yes", "y", "no", "n"}:
            return answer.startswith("y")
        print("Enter yes or no.")


def prompt_scale(
    label: str, default: float, minimum: float, maximum: float = math.inf
) -> float:
    """Prompt for a finite recording scale within the renderer's supported range."""
    while True:
        answer = input(f"{label} [{default:g}]: ").strip()
        try:
            value = float(answer) if answer else default
            if math.isfinite(value) and minimum <= value <= maximum:
                return value
        except ValueError:
            pass
        print("Enter a number in the indicated range.")


def main() -> None:
    """Read command-line recording settings and run against the selected Django project."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("source", nargs="?", type=Path)
    parser.add_argument("output", nargs="?", type=Path)
    parser.add_argument("--base-url", help="Running demo site")
    parser.add_argument("--storage-state", type=Path, help="Playwright sign-in state")
    parser.add_argument(
        "--login", action="store_true", help="Sign in interactively before capture"
    )
    parser.add_argument(
        "--revision", type=int, help="YAML revision number (default: latest)"
    )
    parser.add_argument(
        "--value",
        action="append",
        default=[],
        metavar="STEP=TEXT",
        help="Field value as STEP=TEXT or STEP.HIGHLIGHT=TEXT",
    )
    parser.add_argument(
        "--background-music",
        type=Path,
        help="Quiet music bed, looped to the video duration",
    )
    parser.add_argument(
        "--title",
        action=argparse.BooleanOptionalAction,
        help="Show branded opening and closing title cards (default on)",
    )
    parser.add_argument(
        "--header",
        action=argparse.BooleanOptionalAction,
        help="Show the step caption above the page (default on)",
    )
    parser.add_argument(
        "--zoom",
        "--zoom-factor",
        "--page-scale",
        dest="page_scale",
        type=float,
        nargs="?",
        const=1.0,
        help="Browser page zoom, 0.25 to 5 (1 = normal size, the default)",
    )
    parser.add_argument(
        "--no-zoom",
        action="store_true",
        help="Use normal size unless an explicit page scale is supplied",
    )
    parser.add_argument(
        "--introduction",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Introduce the tutorial using its description (spoken with narration, typed otherwise)",
    )
    parser.add_argument(
        "--generate-voice",
        action="store_true",
        help="Narrate each filmed step with OpenRouter (requires OPENROUTER_API_KEY)",
    )
    parser.add_argument(
        "--voice-model",
        help="OpenRouter speech model supporting MP3 or WAV output",
        default="",
    )
    parser.add_argument(
        "--voice",
        help="Voice supported by the selected model (choose in interactive mode)",
    )
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="Prompt for recording settings and editable tutorial targets",
    )
    parser.add_argument("--fps", type=int, help="Frames per second (default 60)")
    args = parser.parse_args()
    if args.interactive:
        if args.source is None:
            choices = sorted(
                path
                for path in (Path(__file__).resolve().parents[2] / "tutorials").glob(
                    "*.yaml"
                )
                if path.name != "topics.yaml"
            )
            for index, choice in enumerate(choices, start=1):
                print(f"{index}. {choice.stem}")
            while args.source is None:
                answer = input("Tutorial number or YAML path: ").strip()
                if answer.isdecimal() and 1 <= int(answer) <= len(choices):
                    args.source = choices[int(answer) - 1]
                elif Path(answer).expanduser().is_file():
                    args.source = Path(answer).expanduser()
        if args.output is None:
            default_output = f"{args.source.stem}.mp4"
            args.output = Path(
                input(f"Output [{default_output}]: ").strip() or default_output
            ).expanduser()
        if not args.base_url:
            args.base_url = (
                input("Demo URL [http://localhost:8000]: ").strip()
                or "http://localhost:8000"
            )
        if not args.login and not args.storage_state:
            state = input("Sign-in state file (Enter for demo sign-in): ").strip()
            args.storage_state = Path(state).expanduser() if state else None
            args.login = not state
        if args.revision is None:
            number = input("Tutorial revision [latest]: ").strip()
            if number and not number.isdecimal():
                parser.error("revision must be an integer")
            args.revision = int(number) if number else None
        if args.fps is None:
            rate = input(f"Frames per second [{DEFAULT_FPS}]: ").strip()
            if rate and not rate.isdecimal():
                parser.error("fps must be a positive integer")
            args.fps = int(rate) if rate else DEFAULT_FPS
        if args.page_scale is None and not args.no_zoom:
            args.page_scale = prompt_scale(
                "Browser page zoom (0.25 to 5; 1 is 100%)", 1, 0.25, 5
            )
        if args.title is None:
            args.title = prompt_toggle("Show branded title cards?", True)
        if args.header is None:
            args.header = prompt_toggle("Show the step caption above the page?", True)
        if args.introduction is None:
            args.introduction = prompt_toggle(
                "Include the tutorial introduction?", True
            )
        if args.background_music is None:
            args.background_music = prompt_sound("Background music", None)
        if not args.generate_voice:
            args.generate_voice = prompt_toggle("Generate voice narration?", False)
        if args.generate_voice and not args.voice_model:
            args.voice_model = input("OpenRouter speech model: ").strip()
    if not (args.source and args.output and args.base_url):
        parser.error(
            "source, output and --base-url are required (or use --interactive)"
        )
    if args.fps is not None and args.fps < 1:
        parser.error("fps must be a positive integer")
    if any("=" not in entry for entry in args.value):
        parser.error("--value requires STEP=TEXT")
    import django

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()
    print(
        generate_tutorial_video(
            args.source,
            args.output,
            base_url=args.base_url,
            storage_state=args.storage_state,
            login=args.login,
            revision=args.revision,
            background_music=args.background_music,
            title=args.title is not False,
            header=args.header is not False,
            introduction=args.introduction is not False,
            generate_voice=args.generate_voice,
            voice_model=args.voice_model,
            voice=args.voice,
            fps=args.fps or DEFAULT_FPS,
            interactive=args.interactive,
            page_scale=1.0 if args.page_scale is None else args.page_scale,
            values=dict(entry.split("=", 1) for entry in args.value),
        )
    )


if __name__ == "__main__":
    main()
