"""Exercise cancellation through the real CLI, renderer, and FFmpeg process."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

Image = pytest.importorskip("PIL.Image")

pytestmark = pytest.mark.skipif(
    os.name != "posix" or shutil.which("ffmpeg") is None,
    reason="requires POSIX signals and FFmpeg",
)
ROOT = Path(__file__).resolve().parents[1]

_RUN_AND_SIGNAL = """
import os
import runpy
import signal
import sys
from pathlib import Path

import timelapse_render

signal_name, phase, marker, *cli_args = sys.argv[1:]

class SignallingWriter(timelapse_render.FfmpegVideoWriter):
    def write(self, frame):
        super().write(frame)
        if phase == 'frame':
            os.kill(os.getpid(), getattr(signal, signal_name))

    def release(self):
        if phase == 'finalize':
            os.kill(os.getpid(), getattr(signal, signal_name))
        super().release()
        Path(marker).write_text('released and reaped')

    def terminate(self):
        super().terminate()
        assert self.returncode is not None
        Path(marker).write_text('terminated and reaped')

timelapse_render.FfmpegVideoWriter = SignallingWriter
sys.argv = ['jadiv-timelapse_cli.py', *cli_args]
runpy.run_path(sys.argv[0], run_name='__main__')
"""


@pytest.mark.parametrize(
    ("signal_name", "phase", "encoder_result"),
    [("SIGTERM", "frame", "terminated and reaped"),
     ("SIGHUP", "frame", "terminated and reaped"),
     ("SIGTERM", "finalize", "released and reaped")],
)
def test_cli_signals_remove_partial_video_without_replacing_output(
    tmp_path, signal_name, phase, encoder_result
):
    photos = tmp_path / "photos"
    photos.mkdir()
    for name in ("a.png", "b.png"):
        Image.new("RGB", (96, 64), "blue").save(photos / name)
    output = tmp_path / "out.mp4"
    output.write_bytes(b"previous completed video")
    marker = tmp_path / "encoder.txt"

    result = subprocess.run(
        [sys.executable, "-c", _RUN_AND_SIGNAL,
         signal_name, phase, str(marker), str(photos), str(output),
         "--resolution", "original", "--no-watermark", "--quiet"],
        cwd=ROOT, capture_output=True, text=True, timeout=20,
    )

    assert result.returncode == 130, result.stderr
    assert marker.read_text() == encoder_result
    assert output.read_bytes() == b"previous completed video"
    assert not list(tmp_path.glob(".timelapse-*.mp4"))
