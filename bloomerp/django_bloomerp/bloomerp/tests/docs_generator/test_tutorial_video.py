"""Exercise the video generator's framed and full-viewport output modes."""

from io import BytesIO
from pathlib import Path
from subprocess import Popen
from tempfile import TemporaryDirectory
from typing import cast
from unittest.mock import Mock, patch

from django.test import SimpleTestCase
from PIL import Image, ImageDraw
from playwright.sync_api import Page

from bloomerp.docs_generator.tutorials.generate_video import (
    FULLSCREEN_SIZE,
    SCREEN,
    SIZE,
    Camera,
    Recording,
    RenderSettings,
    main,
    prepare_picture,
)


class TutorialVideoTests(SimpleTestCase):
    """Check frame geometry, legacy defaults and unframed review behavior."""

    def test_full_viewport_preserves_all_edges(self) -> None:
        """Encode each edge at its native position without any decorative mask."""
        screenshot = Image.new("RGB", FULLSCREEN_SIZE, "white")
        draw = ImageDraw.Draw(screenshot)
        width, height = FULLSCREEN_SIZE
        draw.line((0, 0, width - 1, 0), fill="red", width=1)
        draw.line((0, height - 1, width - 1, height - 1), fill="blue", width=1)
        draw.line((0, 1, 0, height - 2), fill="green", width=1)
        draw.line((width - 1, 1, width - 1, height - 2), fill="orange", width=1)
        payload = BytesIO()
        screenshot.save(payload, format="PNG")
        stream = BytesIO()
        encoder = cast(Popen[bytes], Mock(stdin=stream))
        camera = Camera(encoder, FULLSCREEN_SIZE, fps=1, background=False)
        with patch(
            "bloomerp.docs_generator.tutorials.generate_video.capture_browser_frame",
            return_value=payload.getvalue(),
        ):
            camera.film(cast(Page, Mock()), "This caption is suppressed", None, 1)
        image = Image.frombytes("RGB", FULLSCREEN_SIZE, stream.getvalue())
        self.assertEqual(len(stream.getvalue()), width * height * 3)
        for point in [(0, 0), (0, 20), (width - 1, 20), (width - 1, height - 1)]:
            with self.subTest(point=point):
                self.assertEqual(image.getpixel(point), screenshot.getpixel(point))
        self.assertFalse(camera.header)
        self.assertEqual(camera.offset, (0, 0))

    def test_branded_frame_still_default(self) -> None:
        """Leave the historic resolution and inset browser unchanged by default."""
        camera = Camera(cast(Popen[bytes], Mock()), SCREEN)
        self.assertTrue(camera.framed)
        self.assertTrue(camera.header)
        self.assertEqual(camera.size, SIZE)
        self.assertEqual(camera.screen, SCREEN)
        self.assertNotEqual(camera.offset, (0, 0))

    def test_unframed_review_does_not_require_header_image(self) -> None:
        """Re-use the entire original video without compositing an absent header strip."""
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            recording = Recording(1, 10, 0, 0, 10, [], [], background=False)
            settings = RenderSettings(str(folder / "output.mp4"), header=False)
            with patch("subprocess.run") as run:
                self.assertEqual(
                    prepare_picture(folder, recording, settings, "ffmpeg", [(0, 10)]),
                    folder / "tutorial.mp4",
                )
            run.assert_not_called()

    def test_cli_passes_background_flag(self) -> None:
        """Expose the boolean at the same CLI used to generate existing videos."""
        for arguments, expected in [([], True), (["--no-background"], False)]:
            with (
                self.subTest(background=expected),
                patch(
                    "sys.argv",
                    [
                        "generate_video",
                        "test.yaml",
                        "test.mp4",
                        "--base-url",
                        "http://localhost:8000",
                        *arguments,
                    ],
                ),
                patch(
                    "bloomerp.docs_generator.tutorials.generate_video.generate_tutorial_video",
                    return_value=Path("test.mp4"),
                ) as generate,
            ):
                main()
            self.assertEqual(generate.call_args.kwargs["background"], expected)
