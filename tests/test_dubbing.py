from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import numpy as np
import soundfile as sf

from captions import parse
from engine import RATE, assemble


class DubbingTests(unittest.TestCase):
    def test_bilingual_lines_and_inline_breaks(self):
        for separator in ("\n", "<br />", r"\N", " | ", " "):
            block = (
                "1\n00:00:01,000 --> 00:00:03,000\n使用 AI/ML。"
                + separator
                + "Use AI/ML."
            )
            self.assertEqual(
                parse(block.encode("utf-8-sig")),
                [dict(start=1000, end=3000, zh="使用 AI/ML。", en="Use AI/ML.")],
            )

    def test_vtt_and_missing_track(self):
        cue = parse("WEBVTT\n\n00:01.400 --> 00:04.500\n<i>Hello!</i>".encode())[0]
        self.assertEqual((cue["en"], cue["zh"]), ("Hello!", ""))

    def test_identical_timecodes(self):
        stamp = "00:00:00,000 --> 00:00:04,000"
        cues = parse(
            f"1\n{stamp}\nWelcome\nback!\n\n2\n{stamp}\n欢迎回来".encode("utf-16")
        )
        self.assertEqual(len(cues), 1)
        self.assertEqual(cues[0]["en"], "Welcome back!")
        self.assertEqual(cues[0]["zh"], "欢迎回来")

    def test_invalid_range(self):
        with self.assertRaises(ValueError):
            parse(b"1\n00:00:03,000 --> 00:00:01,200\nHello.")

    def test_gap_and_overflow(self):
        with TemporaryDirectory() as temp:
            target = Path(temp) / "track.wav"
            snippet = Path(temp) / "reference.wav"
            sf.write(snippet, np.random.default_rng(1).normal(0, 0.1, RATE * 2), RATE)
            cue = SimpleNamespace(number=1, start=500, end=1000)
            for mode, end, expected in (
                ("natural", 2500, []),
                ("natural", 1000, [1]),
                ("strict", 1000, []),
            ):
                warnings = assemble(
                    [(cue, snippet)], target, end, 1.25, mode, lambda: False, early=0
                )
                self.assertEqual(warnings, expected)
                samples, sr = sf.read(target)
                self.assertFalse(samples[: sr // 2].any())
                if expected:
                    self.assertGreater(len(samples), sr)
                else:
                    self.assertEqual(len(samples), end * sr // 1000)
