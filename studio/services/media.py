"""FFmpeg helpers: probing, automatic validation, frame grabs, and final assembly."""
import json
import random
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings

from studio.services import captions

W, H, FPS = 1080, 1920, 30


class MediaError(Exception):
    pass


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise MediaError(f"{cmd[0]} failed: {proc.stderr[-1500:]}")
    return proc


def probe(path: Path) -> dict:
    out = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)])
    data = json.loads(out.stdout)
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    return {
        "duration": float(data.get("format", {}).get("duration", 0) or 0),
        "width": int(video["width"]) if video else 0,
        "height": int(video["height"]) if video else 0,
        "has_video": video is not None,
        "has_audio": audio is not None,
        "video_codec": video.get("codec_name") if video else None,
    }


def black_fraction(path: Path, duration: float) -> float:
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(path), "-vf", "blackdetect=d=0.3:pix_th=0.10", "-an", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    total = sum(float(x) for x in re.findall(r"black_duration:([\d.]+)", proc.stderr))
    return total / duration if duration else 1.0


@dataclass
class Check:
    ok: bool
    problems: list


def validate_clip(path: Path, min_seconds: float = 2.0, allow_landscape: bool = False) -> Check:
    problems = []
    try:
        info = probe(path)
    except MediaError as e:
        return Check(False, [f"unreadable file: {e}"])
    if not info["has_video"]:
        problems.append("no video stream")
    if info["duration"] < min_seconds:
        problems.append(f"too short ({info['duration']:.1f}s)")
    if not allow_landscape and info["width"] and info["height"] and info["height"] <= info["width"]:
        problems.append(f"not vertical ({info['width']}x{info['height']})")
    if info["height"] and info["height"] < 700:
        problems.append(f"resolution too low ({info['width']}x{info['height']})")
    if info["has_video"] and info["duration"] and black_fraction(path, info["duration"]) > 0.4:
        problems.append("mostly black frames")
    return Check(not problems, problems)


def validate_final(path: Path, expected_seconds: float) -> Check:
    problems = []
    info = probe(path)
    if (info["width"], info["height"]) != (W, H):
        problems.append(f"wrong size {info['width']}x{info['height']}")
    if not info["has_audio"]:
        problems.append("no audio track")
    if info["video_codec"] != "h264":
        problems.append(f"codec {info['video_codec']} is not h264")
    if abs(info["duration"] - expected_seconds) > 1.5:
        problems.append(f"duration {info['duration']:.1f}s, expected about {expected_seconds:.1f}s")
    if not 3 <= info["duration"] <= 180:
        problems.append("Reels must be 3-180 seconds")
    if black_fraction(path, info["duration"]) > 0.2:
        problems.append("too many black frames")
    return Check(not problems, problems)


def grab_frames(path: Path, count: int = 3) -> list[bytes]:
    duration = probe(path)["duration"]
    frames = []
    for i in range(count):
        t = duration * (i + 1) / (count + 1)
        proc = subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1",
             "-vf", "scale=540:-2", "-f", "image2", "-c:v", "mjpeg", "pipe:1"],
            capture_output=True,
        )
        if proc.returncode == 0 and proc.stdout:
            frames.append(proc.stdout)
    return frames


def contact_sheet(path: Path, count: int = 3, width: int = 240) -> bytes:
    """One small JPEG with `count` frames side by side: a single cheap image for frame QA."""
    duration = probe(path)["duration"]
    step = duration / (count + 1)
    vf = f"fps=1/{step:.3f},scale={width}:-2,tile={count}x1"
    proc = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-ss", f"{step / 2:.2f}", "-i", str(path), "-vf", vf, "-frames:v", "1",
         "-q:v", "4", "-f", "image2", "-c:v", "mjpeg", "pipe:1"],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        frames = grab_frames(path, 1)
        if not frames:
            raise MediaError("could not grab frames")
        return frames[0]
    return proc.stdout


# ---------------------------------------------------------------- timing from voice alignment

def scene_timings(narrations: list[str], alignment: dict, audio_seconds: float, tail: float = 0.6) -> list[float]:
    """Seconds each scene lasts, derived from where each scene's narration starts in the voiceover."""
    starts_chars, pos = [], 0
    for text in narrations:
        starts_chars.append(pos)
        pos += len(text) + 1  # the joining space
    char_starts = alignment.get("character_start_times_seconds") or []
    def time_at(char_index):
        if not char_starts:
            return None
        return char_starts[min(char_index, len(char_starts) - 1)]
    bounds = []
    for i, c in enumerate(starts_chars):
        t = 0.0 if i == 0 else time_at(c)
        bounds.append(t)
    end = audio_seconds + tail
    if any(b is None for b in bounds):  # no alignment: split evenly by characters
        total = sum(len(n) for n in narrations) or 1
        return [end * len(n) / total for n in narrations]
    bounds.append(end)
    return [max(0.8, bounds[i + 1] - bounds[i]) for i in range(len(narrations))]


def alignment_words(alignment: dict) -> list[tuple[float, float, str]]:
    """Spoken words with their times, from ElevenLabs' character alignment."""
    chars = alignment.get("characters") or []
    starts = alignment.get("character_start_times_seconds") or []
    ends = alignment.get("character_end_times_seconds") or []
    words, cur, w_start, w_end = [], "", None, None
    for ch, s, e in zip(chars, starts, ends):
        if ch.isspace():
            if cur:
                words.append((w_start, w_end, cur))
            cur, w_start = "", None
            continue
        if w_start is None:
            w_start = s
        cur += ch
        w_end = e
    if cur:
        words.append((w_start, w_end, cur))
    return words


def line_words(lines: list[dict], script: str = "hinglish") -> list[tuple[float, float, str]]:
    """Words of skit dialogue with times. lines: [{start, end, roman, devanagari, words?}].
    Devanagari uses the voice's word timings when there are any; Hinglish spreads the Roman words over the
    time the line is spoken (the voice reads Devanagari, so its timings don't match Roman words)."""
    out = []
    for line in lines:
        start, end = float(line["start"]), float(line["end"])
        if script == "devanagari" and line.get("words"):
            out += [(float(w[0]), float(w[1]), w[2]) for w in line["words"]]
            continue
        text = line.get("devanagari" if script == "devanagari" else "roman") or line.get("roman") or ""
        words = text.split()
        total = sum(len(w) + 1 for w in words) or 1
        t = start
        for w in words:
            d = (end - start) * (len(w) + 1) / total
            out.append((t, t + d, w))
            t += d
    return out


def _plain_groups(words, per_line):
    return [(g[0][0], g[-1][1], " ".join(w[2] for w in g)) for g in captions.group_words(words, per_line)]


def caption_events(alignment: dict, words_per_line: int = 3) -> list[tuple[float, float, str]]:
    return _plain_groups(alignment_words(alignment), words_per_line)


def line_caption_events(lines: list[dict], script: str = "hinglish", words_per_line: int = 3) -> list:
    return _plain_groups(line_words(lines, script), words_per_line)


def _ass_time(t: float) -> str:
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _ass_escape(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def write_ass(path: Path, words, overlays, style: dict | None = None) -> Path:
    """words: [(start, end, word)] spoken words, grouped and styled by `style` (see captions.py);
    overlays: [(start, end, text)] scene titles."""
    style = captions.clean(style)
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{captions.ass_style_line(style, W, H)}
Style: Title,{style["font"]},64,&H0000E5FF,&H0000E5FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,5,2,8,80,80,260,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    if not style["enabled"]:  # subtitles turned off: no captions and no scene titles
        overlays, words = [], []
    for s, e, text in overlays:
        if text:
            lines.append(f"Dialogue: 0,{_ass_time(s)},{_ass_time(e)},Title,,0,0,0,,{_ass_escape(text.upper())}\n")
    for s, e, name, text in captions.dialogue_events(list(words), style):
        layer = 1 if name == "CaptionBox" else 2
        lines.append(f"Dialogue: {layer},{_ass_time(s)},{_ass_time(e)},{name},,0,0,0,,{text}\n")
    path.write_text("".join(lines), encoding="utf-8")
    return path


def preview_frame(style: dict, text: str, out: Path, background: Path | None = None, at_word: int = 1) -> Path:
    """One 1080x1920 JPEG showing `text` captioned with `style`, rendered by the same subtitle engine as
    the final video. background: a clip to take a frame from (else a plain gradient)."""
    work = out.parent
    words = captions.sample_words(text)
    t = words[min(at_word, len(words) - 1)][0] + 0.05 if words else 0.1
    ass = write_ass(work / f"{out.stem}.ass", words, [], style)
    vf = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,setpts=PTS-STARTPTS"
    if background:
        src = ["-ss", "1", "-i", str(background)]
    else:
        src = ["-f", "lavfi", "-i", f"gradients=s={W}x{H}:c0=0x2b3a55:c1=0x7a4b6e:d=1:r=1"]
    fontsdir = str(Path(settings.FONT_PATH).parent)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", *src, "-frames:v", "1",
           "-vf", f"{vf},setpts=PTS+{t:.2f}/TB,subtitles={ass.name}:fontsdir={fontsdir}",
           "-q:v", "3", out.name]
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=work)
    if proc.returncode != 0 or not out.exists():
        raise MediaError(f"preview failed: {proc.stderr[-800:]}")
    return out


# ---------------------------------------------------------------- assembly

def normalize_clip(src: Path, dest: Path, seconds: float, keep_audio: bool = False) -> Path:
    """Scale/crop to 1080x1920 @30fps, loop if short, cut to exactly `seconds`. Drops the source audio,
    unless keep_audio, then the clip's own sound is kept (silence if it has none)."""
    vf = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},setsar=1"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", str(src)]
    if keep_audio:
        has_audio = probe(src)["has_audio"]
        if not has_audio:
            cmd += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
        cmd += ["-t", f"{seconds:.3f}", "-vf", vf, "-map", "0:v:0", "-map", "0:a:0" if has_audio else "1:a:0",
                "-af", "apad", "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2"]
    else:
        cmd += ["-t", f"{seconds:.3f}", "-vf", vf, "-an"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", str(dest)]
    run(cmd)
    return dest


def pick_music() -> Path | None:
    folder = Path(settings.MUSIC_DIR)
    tracks = [p for p in folder.glob("*") if p.suffix.lower() in (".mp3", ".m4a", ".wav", ".aac")] if folder.exists() else []
    return random.choice(tracks) if tracks else None


def assemble(clips: list[Path], durations: list[float], voice: Path | None, ass: Path, out: Path,
             music: Path | None = None, music_volume: float = 0.12) -> Path:
    """voice=None keeps each clip's own sound (e.g. Veo's generated speech) instead of a voiceover."""
    work = out.parent
    keep = voice is None
    normalized = [normalize_clip(c, work / f"norm_{i:02d}.mp4", d, keep_audio=keep)
                  for i, (c, d) in enumerate(zip(clips, durations))]
    concat_list = work / "concat.txt"
    concat_list.write_text("".join(f"file '{p.name}'\n" for p in normalized))
    joined = work / "joined.mp4"
    run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(concat_list), "-c", "copy",
         str(joined)])
    total = sum(durations)
    fontsdir = str(Path(settings.FONT_PATH).parent)
    vf = f"subtitles={ass.name}:fontsdir={fontsdir}"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", joined.name]
    speech = "[0:a]" if keep else "[1:a]"
    if not keep:
        cmd += ["-i", str(voice)]
    if music:
        cmd += ["-stream_loop", "-1", "-i", str(music)]
        fade_start = max(0.0, total - 1.5)
        audio = (f"{speech}volume=1.0,apad[v];[{1 if keep else 2}:a]volume={music_volume},"
                 f"afade=t=out:st={fade_start:.2f}:d=1.5[m];"
                 f"[v][m]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]")
    else:
        audio = f"{speech}apad[a]"
    cmd += [
        "-filter_complex", f"[0:v]{vf}[vout];{audio}", "-map", "[vout]", "-map", "[a]", "-t", f"{total:.3f}",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-profile:v", "high", "-pix_fmt", "yuv420p",
        "-r", str(FPS), "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-movflags", "+faststart", out.name,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=work)
    if proc.returncode != 0:
        raise MediaError(f"final render failed: {proc.stderr[-1500:]}")
    return out
