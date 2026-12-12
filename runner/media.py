"""Build the exact, clip-relative media used by both the player and the transcriber."""
import json
import math
from pathlib import Path
import re
from urllib.request import urlopen, Request
import subprocess
import shutil
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PREVIEW_SECONDS = 15
MAX_FULL_SECONDS = 20 * 60


class JobError(Exception):
    """A message suitable for the job owner."""


class SourceUnavailable(JobError):
    def __init__(self):
        super().__init__("YouTube could not deliver this recording. No model reviews ran on this attempt. Try again later.")


def duration(path):
    result = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                                      "format=duration", "-of", "csv=p=0", str(path)], text=True)
    return float(result.strip())


def length_for(total, start, mode, end=None):
    if not math.isfinite(total) or total <= start:
        raise JobError("The start time is past the end of the video.")
    if end is not None and end <= start:
        raise JobError("The end time must be after the start time.")
    length = (min(total, end) if end is not None else total) - start
    if mode == "preview":
        return min(PREVIEW_SECONDS, length)
    if length > MAX_FULL_SECONDS:
        raise JobError("Full transcriptions support up to 20 minutes from the selected start time.")
    return length


def still_picture(video):
    """Return true only after every decoded video frame has the same pixel hash."""
    command = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-threads", "1", "-i", str(video), "-map", "0:v:0",
               "-an", "-fps_mode", "passthrough", "-threads", "1", "-f", "framemd5", "-"]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as process:
        first = None
        try:
            for line in process.stdout:
                if line.startswith("#") or not line.strip():
                    continue
                digest = line.rsplit(",", 1)[-1].strip()
                if not re.fullmatch(r"[0-9a-f]{32}", digest) or (first is not None and digest != first):
                    return False
                first = digest
            return process.wait() == 0 and first is not None
        finally:
            if process.poll() is None:
                process.terminate()


def library_song(video_id):
    catalog = json.loads((ROOT / "public/data/songs.json").read_text())
    return next((song for song in catalog if song["id"] == video_id), None)


def library_source(video_id):
    song = library_song(video_id)
    if song:
        path = ROOT / "public" / song["video"].split("?", 1)[0].lstrip("/")
        if path.is_file():
            return path, song["title"], song["artist"]
    return None


YOUTUBE_BASE = ["yt-dlp", "--ignore-config", "--no-plugin-dirs", "--no-cache-dir", "--no-playlist",
           "--no-cookies", "--no-cookies-from-browser", "--no-progress", "--no-warnings"]
YOUTUBE = [*YOUTUBE_BASE, "--socket-timeout", "20", "--retries", "2", "--extractor-retries", "1",
           "-f", "bv[height<=720][vcodec^=avc1][protocol=https]+ba[protocol=https]/b[height<=720][protocol=https]/bv[height<=720]+ba/b"]


def watch_page_duration(video_id):
    url = "https://www.youtube.com/watch?v=" + video_id
    request = Request(url, headers={"User-Agent":"TabSession/1.0", "Accept":"text/html"})
    with urlopen(request, timeout=3) as response:
        page = response.read(2 * 1024**2).decode("utf-8", errors="replace")
    match = re.search(r"\bytInitialPlayerResponse\s*=\s*", page)
    if not match:
        return None
    player, _ = json.JSONDecoder().raw_decode(page, match.end())
    details = player.get("videoDetails", {})
    if (player.get("playabilityStatus", {}).get("status") != "OK"
            or details.get("videoId") != video_id or details.get("isLiveContent")):
        return None
    seconds = float(details.get("lengthSeconds") or 0)
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def youtube_duration(video_id):
    recording = library_source(video_id)
    if recording:
        return duration(recording[0])
    try:
        seconds = watch_page_duration(video_id)
        if seconds:
            return seconds
    except (OSError, ValueError, AttributeError):
        pass
    # A partial metadata print can return literal NA values even when the same
    # public video has playable formats. Select formats as the generation path does.
    try:
        output = subprocess.check_output([
            *YOUTUBE, "--socket-timeout", "5", "--retries", "0", "--extractor-retries", "0",
            "--skip-download", "--dump-single-json", "--", "https://www.youtube.com/watch?v=" + video_id,
        ], text=True, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=10)
        info = json.loads(output)
        seconds = float(info.get("duration") or 0)
        if (info.get("id") == video_id and info.get("live_status") in ("not_live", "was_live")
                and math.isfinite(seconds) and seconds > 0):
            return seconds
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        pass
    return None


def youtube_source(video_id, start, mode, temp, end=None):
    # A fixed watch URL is the only network input. Keep signed media URLs transient.
    url = "https://www.youtube.com/watch?v=" + video_id
    info_path = temp / "info.json"
    try:
        with info_path.open("w") as stream:
            subprocess.run([*YOUTUBE, "--dump-single-json", "--", url],
                           stdout=stream, stderr=subprocess.DEVNULL, timeout=90, check=True)
        info = json.loads(info_path.read_text())
        if info.get("id") != video_id or info.get("is_live") or not info.get("duration"):
            raise JobError("Choose a finished public YouTube video with a known duration.")
        length = length_for(float(info["duration"]), start, mode, end)
        title, artist = info.get("track") or info["title"], info.get("artist") or info.get("uploader") or ""
        # yt-dlp passes range seeks to FFmpeg for separate audio and video streams.
        # Accurate cuts need re-encoding at the first frame, including non-keyframe starts.
        subprocess.run([*YOUTUBE, "--load-info-json", str(info_path),
                        "--download-sections", f"*{start}-{start+length:.6f}", "--force-keyframes-at-cuts",
                        "--merge-output-format", "mkv", "--max-filesize", "768M",
                        "-o", str(temp / "source.%(ext)s")],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=1200)
        sources = [p for p in temp.glob("source.*") if p.suffix in (".mkv", ".mp4", ".webm", ".mov")]
        if len(sources) != 1:
            raise SourceUnavailable()
        return sources[0], 0, length, title, artist
    except (subprocess.SubprocessError, KeyError, ValueError, OSError) as exc:
        raise SourceUnavailable() from exc


def prepare(folder, video_id, start, mode, end=None):
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        temp = Path(tmp)
        library = library_source(video_id)
        if library:
            source, title, artist = library
            offset, length = start, length_for(duration(source), start, mode, end)
        else:
            source, offset, length, title, artist = youtube_source(video_id, start, mode, temp, end)
        video, poster = temp / "performance.mp4", temp / "poster.jpg"
        if library and mode == "full" and start == 0 and end is None:
            shutil.copyfile(source, video)
        else:
            subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-ss", str(offset),
                            "-i", str(source), "-t", str(length), "-map", "0:v:0", "-map", "0:a:0",
                            "-map_metadata", "-1", "-vf",
                            "scale=w='min(1280,iw)':h='min(720,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1",
                            "-c:v", "libx264", "-threads", "3", "-preset", "veryfast", "-crf", "22",
                            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
                            str(video)], check=True, timeout=1200)
        seconds = duration(video)
        if abs(seconds - length) > 1.5:
            raise JobError("The downloaded recording ended before the selected passage.")
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-ss", str(min(seconds / 2, 1)),
                        "-i", str(video), "-frames:v", "1", "-q:v", "3", str(poster)], check=True, timeout=60)
        if not poster.is_file():
            raise JobError("The selected passage contains no video frames.")
        video.replace(folder / video.name)
        poster.replace(folder / poster.name)
        return {"title":title, "artist":artist, "source":"https://www.youtube.com/watch?v=" + video_id
                + (f"&t={start}s" if start else ""), "sourceStartSeconds":start}
