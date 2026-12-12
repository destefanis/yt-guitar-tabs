import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

import motion
from media import JobError, length_for


def synthetic_video(path, still_seconds, moving_seconds):
    # A still title card, then a small block that moves every frame like a picking hand.
    total = still_seconds + moving_seconds
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=gray:s=160x90:r=12:d={total}",
                    "-f", "lavfi", "-i", f"color=white:s=30x30:r=12:d={total}",
                    "-filter_complex", f"[0][1]overlay=x='20+100*abs(sin(t*9))':y=30:enable='gte(t,{still_seconds})'",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)], check=True)


class HandMotionTests(unittest.TestCase):
    def test_static_intro_is_not_playing(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "clip.mp4"
            synthetic_video(video, 5, 6)
            intervals = motion.active_intervals(motion.activity(video))
        self.assertEqual(len(intervals), 1)
        self.assertGreater(intervals[0][0], 4)
        self.assertLess(intervals[0][0], 5.2)
        self.assertGreater(intervals[0][1], 10.5)

    def test_notes_in_the_intro_are_dropped(self):
        notes = [{"start":t} for t in (0.5, 1.5, 3.0, 5.5, 6.0, 7.5, 9.0)]
        kept, dropped = motion.keep_playing(notes, [[4.5, 11.0]])
        self.assertEqual([n["start"] for n in dropped], [0.5, 1.5, 3.0])
        self.assertEqual(len(kept), 4)

    def test_trimming_that_would_remove_most_notes_is_skipped(self):
        notes = [{"start":t} for t in range(10)]
        kept, dropped = motion.keep_playing(notes, [[9.5, 10]])
        self.assertEqual((len(kept), dropped), (10, []))

    def test_no_motion_anywhere_gives_no_intervals(self):
        self.assertIsNone(motion.active_intervals(np.zeros(200)))

    def test_short_pauses_stay_inside_one_playing_stretch(self):
        signal = np.full(160, 0.05)
        signal[40:48] = 0  # One second of stillness between phrases.
        self.assertEqual(motion.active_intervals(signal), [[0.0, 20.0]])

    def test_edges_shorter_than_the_idle_minimum_are_kept(self):
        signal = np.full(160, 0.05)
        signal[:8] = 0
        self.assertEqual(motion.active_intervals(signal)[0][0], 0.0)


class EndTimeTests(unittest.TestCase):
    def test_end_time_limits_a_full_track(self):
        self.assertEqual(length_for(300, 20, "full", 200), 180)
        self.assertEqual(length_for(300, 20, "full", 900), 280)

    def test_end_time_must_follow_start(self):
        with self.assertRaises(JobError):
            length_for(300, 20, "full", 20)


if __name__ == "__main__":
    unittest.main()
