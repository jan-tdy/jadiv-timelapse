"""Exercise cancellation through the real CLI, renderer, and FFmpeg process."""

import os
import shutil
import signal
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
import threading
import signal
import sys
from pathlib import Path

import timelapse_render

signal_name, phase, marker, *cli_args = sys.argv[1:]

original_decode = timelapse_render.imread_unicode

def decode(path):
    frame = original_decode(path)
    if phase == 'decode':
        os.kill(os.getpid(), getattr(signal, signal_name))
    return frame

timelapse_render.imread_unicode = decode

class SignallingWriter(timelapse_render.FfmpegVideoWriter):
    def stall(self):
        os.kill(self._process.pid, signal.SIGSTOP)
        # Send the CLI signal while the encoder operation is blocked.
        threading.Timer(0.2, os.kill, (os.getpid(), getattr(signal, signal_name))).start()

    def write(self, frame):
        if phase == 'blocked-write':
            self.stall()
        super().write(frame)
        if phase == 'frame':
            os.kill(os.getpid(), getattr(signal, signal_name))

    def release(self):
        if phase == 'blocked-wait':
            self.stall()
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
    [("SIGTERM", "blocked-write", "terminated and reaped"),
     ("SIGHUP", "blocked-wait", "terminated and reaped"),
     ("SIGTERM", "decode", None),
     ("SIGTERM", "frame", "terminated and reaped"),
     ("SIGHUP", "frame", "terminated and reaped"),
     ("SIGTERM", "finalize", "released and reaped")],
)
def test_cli_signals_remove_partial_video_without_replacing_output(
    tmp_path, signal_name, phase, encoder_result
):
    photos = tmp_path / "photos"
    photos.mkdir()
    for name in ("a.png", "b.png"):
        if phase == "decode":
            (photos / name).write_bytes(b"broken PNG")
            break
        size = (1024, 768) if phase == "blocked-write" else (96, 64)
        Image.new("RGB", size, "blue").save(photos / name)
    output = tmp_path / "out.mp4"
    output.write_bytes(b"previous completed video")
    marker = tmp_path / "encoder.txt"

    process = subprocess.Popen(
        [sys.executable, "-c", _RUN_AND_SIGNAL,
         signal_name, phase, str(marker), str(photos), str(output),
         "--resolution", "original", "--no-watermark", "--quiet"],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
    )

    try:
        _, stderr = process.communicate(timeout=12)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()

    assert process.returncode == 130, stderr
    if encoder_result is None:
        assert not marker.exists()
    elif phase == "finalize":
        # A fast encoder can exit cleanly before the cancellation poll.
        assert marker.read_text() in {"released and reaped", "terminated and reaped"}
    else:
        assert marker.read_text() == encoder_result
    assert output.read_bytes() == b"previous completed video"
    assert not list(tmp_path.glob(".timelapse-*.mp4"))
