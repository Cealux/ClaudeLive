"""MCP server for Ableton Live, through the ClaudeLive Remote Script (127.0.0.1:9361).

Runs over stdio. Register it with Claude Code, for example:
    claude mcp add ableton --scope user -- <folder>\\.venv\\Scripts\\python.exe <folder>\\mcp_server.py

Most tools map one-to-one onto a Remote Script command with the same name and arguments, so
run_batch can call them too. add_step_pattern, transform_notes and get_meters' peak polling are
done here, on top of those commands.
"""
import json
import random
import re
import sys
from pathlib import Path
from typing import Annotated, Any, Literal

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_client import LiveClient, LiveError  # noqa: E402

INSTRUCTIONS = """\
Controls the Ableton Live set open on this computer, through the ClaudeLive Remote Script.

- Start with get_song. Tracks: index from 0, name, 'return:A' or 'master'. Session clips: track + slot.
  Arrangement clips: track + arrangement_index (listed by get_track) or at=<beat>.
- Times and lengths are in beats (quarter notes); a 4/4 bar is 4 beats. Note starts are relative to
  the clip start.
- Pitches are MIDI numbers or names, and Live names 60 'C3' (so C1 = 36, where Drum Racks put the kick).
- Sounds: browser_search, then load_device with the uri; or insert_device for Live's own devices
  (Drift, Operator, Wavetable, Drum Rack, EQ Eight, Reverb ...). get_drum_pads lists a kit's pads, and
  add_step_pattern is the quickest way to write a beat.
- Read 'warnings' in replies: they report notes Live merged and notes outside the clip's loop.
- Changes go into Live's undo history; the undo tool reverts them.
"""

mcp = FastMCP("ableton", instructions=INSTRUCTIONS, log_level="WARNING")
live = LiveClient()

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
CHANGES_LIVE = ToolAnnotations(readOnlyHint=False, openWorldHint=False)


def tool(read_only: bool = False):
    return mcp.tool(structured_output=False, annotations=READ_ONLY if read_only else CHANGES_LIVE)


async def call(cmd: str, params: dict[str, Any] | None = None, timeout: float = 30.0) -> Any:
    clean = {k: v for k, v in (params or {}).items() if v is not None}
    try:
        return await anyio.to_thread.run_sync(lambda: live.call(cmd, clean, timeout))
    except LiveError as e:
        msg = str(e)
        if e.traceback:
            msg += "\n\nTraceback from Live (end):\n" + e.traceback[-1500:]
        raise ToolError(msg) from None


def dump(result: Any) -> str:
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


# ------------------------------------------------------------------ argument types

# Short descriptions on purpose: they repeat in many tools, and INSTRUCTIONS explains addressing.
TrackRef = Annotated[int | str, Field(description="Track index, name, 'return:A' or 'master'")]
OptTrack = Annotated[int | str | None, Field(description="Track index, name, 'return:A' or 'master'")]
Slot = Annotated[int | None, Field(description="Session slot (scene row) from 0")]
ArrIndex = Annotated[int | None, Field(description="Arrangement clip index (get_track)")]
At = Annotated[float | None, Field(description="Arrangement clip playing at this beat")]
Color = Annotated[str | None, Field(description="'#RRGGBB' or a name: red, orange, yellow, lime, "
                                                "green, teal, cyan, blue, purple, pink, grey")]
DeviceRef = Annotated[int | str | None, Field(description="Device index or name")]
Chain = Annotated[int | str | None, Field(description="Rack chain index or name")]
ChainDevice = Annotated[int | str | None, Field(description="Device in that chain (default 0)")]
Pad = Annotated[int | str | None, Field(description="Drum Rack pad: note ('C1') or pad name")]
PadDevice = Annotated[int | str | None, Field(description="Device in that pad (default 0)")]
PitchArg = Annotated[int | str | None, Field(description="MIDI number or name; 60 = 'C3'")]
SceneRef = Annotated[int | str, Field(description="Scene index or name")]
OptScene = Annotated[int | str | None, Field(description="Scene index or name")]


class Note(BaseModel):
    pitch: int | str = Field(description="MIDI number or name; Live names 60 'C3'")
    start: float = Field(description="Start in beats from the clip start")
    duration: float = Field(0.25, gt=0, description="Length in beats")
    velocity: float = Field(100, ge=1, le=127)
    mute: bool = False
    probability: float | None = Field(None, ge=0, le=1, description="Chance the note plays")
    velocity_deviation: float | None = Field(None, ge=-127, le=127, description="Random velocity range")
    release_velocity: float | None = Field(None, ge=0, le=127)


class NoteChange(BaseModel):
    id: int = Field(description="Note id from get_notes")
    pitch: int | str | None = None
    start: float | None = None
    duration: float | None = Field(None, gt=0)
    velocity: float | None = Field(None, ge=1, le=127)
    mute: bool | None = None
    probability: float | None = Field(None, ge=0, le=1)
    velocity_deviation: float | None = Field(None, ge=-127, le=127)


class ParamChange(BaseModel):
    parameter: int | str = Field(description="Parameter index or name (see get_device)")
    value: float | None = Field(None, description="Raw value within the parameter's min-max")
    normalized: float | None = Field(None, ge=0, le=1, description="Position 0-1 across the range")
    display_value: float | str | None = Field(
        None, description="As Live displays it: '-6 dB', '800 Hz', '2.5 kHz', '120 ms', '25L', '40 %'")
    option: str | None = Field(None, description="Choice name for list parameters, e.g. 'Saw'")


class BatchCommand(BaseModel):
    cmd: str = Field(description="Name of one of this server's tools, e.g. 'set_track'")
    params: dict[str, Any] = Field(default_factory=dict, description="That tool's arguments")


def notes_payload(notes: list[Note] | None) -> list[dict] | None:
    return None if notes is None else [n.model_dump(exclude_none=True) for n in notes]


def clip_args(track, slot, arrangement_index, at) -> dict[str, Any]:
    return {"track": track, "slot": slot, "arrangement_index": arrangement_index, "at": at}


def device_args(track, device, chain, chain_device, pad, pad_device) -> dict[str, Any]:
    return {"track": track, "device": device, "chain": chain, "chain_device": chain_device,
            "pad": pad, "pad_device": pad_device}


# ------------------------------------------------------------------ song

@tool(read_only=True)
async def get_song(clips: bool = True) -> str:
    """Overview of the Live set: tempo, time signature, key and scale, transport, every track
    with its devices and Session clips, return tracks, master and scenes. Call this first."""
    return dump(await call("get_song", {"clips": clips}))


@tool(read_only=True)
async def get_track(track: TrackRef) -> str:
    """One track in detail: devices with index and type, Session clips by slot, Arrangement clips
    with start and end, sends, routing, and drum pad names if it has a Drum Rack."""
    return dump(await call("get_track", {"track": track}))


@tool()
async def set_song(tempo: float | None = None, time_signature: str | None = None,
                   root_note: int | str | None = None, scale: str | None = None,
                   scale_mode: bool | None = None, loop: bool | None = None,
                   loop_start: float | None = None, loop_length: float | None = None,
                   metronome: bool | None = None, launch_quantization: str | None = None,
                   swing: float | None = None, groove_amount: float | None = None,
                   position: float | None = None) -> str:
    """Change song settings; only the arguments given change. time_signature like '3/4' or '7/8'.
    root_note like 'C', 'F#', 'Bb'; scale is a Live scale name ('Major', 'Minor', 'Dorian',
    'Minor Pentatonic', ...); scale_mode turns Live's scale highlighting on. loop, loop_start and
    loop_length (beats) set the Arrangement loop; position moves the playhead (beats).
    launch_quantization: none, 8 bars, 4 bars, 2 bars, 1 bar, 1/2, 1/4, 1/8, 1/16 (and 1/2t, 1/4t,
    1/8t, 1/16t, 1/32). swing (0-1) is the MIDI-recording swing; groove_amount (0-1.31) scales
    the groove pool."""
    return dump(await call("set_song", {
        "tempo": tempo, "time_signature": time_signature, "root_note": root_note, "scale": scale,
        "scale_mode": scale_mode, "loop": loop, "loop_start": loop_start, "loop_length": loop_length,
        "metronome": metronome, "launch_quantization": launch_quantization, "swing": swing,
        "groove_amount": groove_amount, "position": position}))


@tool()
async def transport(action: Literal["play", "continue", "stop", "stop_all_clips", "record_on",
                                    "record_off", "session_record_on", "session_record_off",
                                    "back_to_arrangement", "tap_tempo"],
                    from_beat: float | None = None) -> str:
    """Playback control. play starts from the start marker, or from from_beat; continue resumes;
    stop_all_clips stops Session clips; back_to_arrangement lets the Arrangement play again after
    Session clips have taken over tracks."""
    return dump(await call("transport", {"action": action, "from_beat": from_beat}))


@tool()
async def undo(steps: int = 1) -> str:
    """Undo the last steps in Live's history. One tool call can make several steps (for example
    create_clip with a name and notes), so check the result afterwards."""
    return dump(await call("undo", {"steps": steps}))


@tool()
async def redo(steps: int = 1) -> str:
    """Redo steps that undo reverted."""
    return dump(await call("redo", {"steps": steps}))


# ------------------------------------------------------------------ tracks & scenes

@tool()
async def create_track(kind: Literal["midi", "audio", "return"] = "midi", index: int | None = None,
                       name: str | None = None, color: Color = None) -> str:
    """Add a MIDI, audio or return track. index is where to insert it (default: at the end)."""
    return dump(await call("create_track", {"kind": kind, "index": index, "name": name,
                                            "color": color}))


@tool()
async def delete_track(track: TrackRef) -> str:
    """Delete a track or return track (undo brings it back)."""
    return dump(await call("delete_track", {"track": track}))


@tool()
async def duplicate_track(track: TrackRef, name: str | None = None) -> str:
    """Duplicate a track with its devices and clips; the copy goes right after it."""
    return dump(await call("duplicate_track", {"track": track, "name": name}))


@tool()
async def set_track(track: TrackRef, name: str | None = None, color: Color = None,
                    mute: bool | None = None, solo: bool | None = None, arm: bool | None = None,
                    volume_db: float | None = None,
                    pan: Annotated[float | None, Field(ge=-1, le=1)] = None,
                    sends: Annotated[dict[str, float] | None, Field(
                        description="dB per return track, e.g. {\"A\": -12}")] = None,
                    monitoring: Literal["in", "auto", "off"] | None = None,
                    fold: bool | None = None) -> str:
    """Change a track's mixer and settings; only the arguments given change. volume_db: 0 is unity,
    the fader tops out at +6. pan: -1 (left) to 1 (right). fold applies to group tracks."""
    return dump(await call("set_track", {
        "track": track, "name": name, "color": color, "mute": mute, "solo": solo, "arm": arm,
        "volume_db": volume_db, "pan": pan, "sends": sends, "monitoring": monitoring, "fold": fold}))


@tool()
async def create_scene(index: int | None = None, name: str | None = None,
                       tempo: float | None = None) -> str:
    """Add a scene (a row of Session slots), at the end unless index is given."""
    return dump(await call("create_scene", {"index": index, "name": name, "tempo": tempo}))


@tool()
async def set_scene(scene: SceneRef, name: str | None = None, tempo: float | None = None,
                    color: Color = None) -> str:
    """Rename a scene, or give it a tempo or color."""
    return dump(await call("set_scene", {"scene": scene, "name": name, "tempo": tempo,
                                         "color": color}))


@tool()
async def fire_scene(scene: SceneRef) -> str:
    """Launch every clip in a scene."""
    return dump(await call("fire_scene", {"scene": scene}))


@tool()
async def delete_scene(scene: SceneRef) -> str:
    """Delete a scene and the clips in it."""
    return dump(await call("delete_scene", {"scene": scene}))


# ------------------------------------------------------------------ clips

@tool()
async def create_clip(track: TrackRef, slot: int, length: float = 4.0,
                      notes: list[Note] | None = None, name: str | None = None,
                      color: Color = None, overwrite: bool = False,
                      extend_clip: bool = False) -> str:
    """Create a MIDI clip in a Session slot of a MIDI track, optionally with notes. Scenes are
    added if the slot doesn't exist yet. length is in beats (4 = one 4/4 bar). overwrite replaces
    a clip already in the slot; extend_clip lengthens the clip to whole bars so every note plays."""
    return dump(await call("create_clip", {
        "track": track, "slot": slot, "length": length, "notes": notes_payload(notes),
        "name": name, "color": color, "overwrite": overwrite, "extend_clip": extend_clip}))


@tool()
async def create_arrangement_clip(track: TrackRef, start: float, length: float,
                                  notes: list[Note] | None = None, name: str | None = None,
                                  color: Color = None, extend_clip: bool = False) -> str:
    """Create a MIDI clip in the Arrangement at start (beats from the song start), optionally
    with notes (their starts are relative to the clip)."""
    return dump(await call("create_arrangement_clip", {
        "track": track, "start": start, "length": length, "notes": notes_payload(notes),
        "name": name, "color": color, "extend_clip": extend_clip}))


@tool()
async def clip_to_arrangement(track: TrackRef, slot: int, start: float, repeat: int = 1,
                              every: float | None = None) -> str:
    """Copy a Session clip into the Arrangement at start (beats), repeat times back to back, or
    every N beats."""
    return dump(await call("clip_to_arrangement", {"track": track, "slot": slot, "start": start,
                                                   "repeat": repeat, "every": every}))


@tool()
async def create_audio_clip(track: TrackRef, file: str, slot: Slot = None,
                            start: float | None = None) -> str:
    """Put an audio file (full path) on an audio track: in a Session slot, or in the Arrangement
    at start (beats)."""
    return dump(await call("create_audio_clip", {"track": track, "file": file, "slot": slot,
                                                 "start": start}))


@tool(read_only=True)
async def get_clip(track: TrackRef, slot: Slot = None, arrangement_index: ArrIndex = None,
                   at: At = None) -> str:
    """Clip details: length, loop, markers, color, launch mode, and note count (MIDI) or file and
    warping (audio). Pick the clip with slot, or arrangement_index or at."""
    return dump(await call("get_clip", clip_args(track, slot, arrangement_index, at)))


@tool()
async def set_clip(track: TrackRef, slot: Slot = None, arrangement_index: ArrIndex = None,
                   at: At = None, name: str | None = None, color: Color = None,
                   looping: bool | None = None, length: float | None = None,
                   loop_start: float | None = None, loop_end: float | None = None,
                   start_marker: float | None = None, end_marker: float | None = None,
                   muted: bool | None = None,
                   launch_mode: Literal["trigger", "gate", "toggle", "repeat"] | None = None,
                   legato: bool | None = None,
                   velocity_amount: Annotated[float | None, Field(ge=0, le=1)] = None,
                   pitch_coarse: int | None = None, warping: bool | None = None) -> str:
    """Change a clip; only the arguments given change. length sets the loop end and end marker to
    their start + length beats. muted deactivates the clip. pitch_coarse (semitones) and warping
    are for audio clips."""
    params = clip_args(track, slot, arrangement_index, at)
    params.update({"name": name, "color": color, "looping": looping, "length": length,
                   "loop_start": loop_start, "loop_end": loop_end, "start_marker": start_marker,
                   "end_marker": end_marker, "muted": muted, "launch_mode": launch_mode,
                   "legato": legato, "velocity_amount": velocity_amount,
                   "pitch_coarse": pitch_coarse, "warping": warping})
    return dump(await call("set_clip", params))


@tool()
async def delete_clip(track: TrackRef, slot: Slot = None, arrangement_index: ArrIndex = None,
                      at: At = None) -> str:
    """Delete a Session or Arrangement clip."""
    return dump(await call("delete_clip", clip_args(track, slot, arrangement_index, at)))


@tool()
async def duplicate_clip(track: TrackRef, slot: int, to_slot: int, to_track: OptTrack = None,
                         overwrite: bool = False) -> str:
    """Copy a Session clip to another slot, on the same track or on to_track."""
    return dump(await call("duplicate_clip", {"track": track, "slot": slot, "to_slot": to_slot,
                                              "to_track": to_track, "overwrite": overwrite}))


@tool()
async def fire_clip(track: TrackRef, slot: int) -> str:
    """Launch a Session clip (it starts at the next launch-quantization boundary)."""
    return dump(await call("fire_clip", {"track": track, "slot": slot}))


@tool()
async def stop_clip(track: TrackRef) -> str:
    """Stop the Session clip playing on a track."""
    return dump(await call("stop_clip", {"track": track}))


# ------------------------------------------------------------------ notes

@tool()
async def add_notes(track: TrackRef, notes: list[Note], slot: Slot = None,
                    arrangement_index: ArrIndex = None, at: At = None, replace: bool = False,
                    extend_clip: bool = False) -> str:
    """Add notes to a MIDI clip. replace=True clears the clip's notes first. extend_clip=True
    lengthens the clip to whole bars so every note plays. Live merges overlapping notes of the same
    pitch; the reply says how many were kept."""
    params = clip_args(track, slot, arrangement_index, at)
    params.update({"notes": notes_payload(notes), "replace": replace, "extend_clip": extend_clip})
    return dump(await call("add_notes", params))


@tool(read_only=True)
async def get_notes(track: TrackRef, slot: Slot = None, arrangement_index: ArrIndex = None,
                    at: At = None, low_pitch: PitchArg = None, high_pitch: PitchArg = None,
                    from_beat: float | None = None, to_beat: float | None = None) -> str:
    """A MIDI clip's notes, sorted by time, with ids for update_notes and remove_notes. Optionally
    only a pitch range and/or a time range (beats)."""
    params = clip_args(track, slot, arrangement_index, at)
    params.update({"low_pitch": low_pitch, "high_pitch": high_pitch, "from_beat": from_beat,
                   "to_beat": to_beat})
    return dump(await call("get_notes", params))


@tool()
async def remove_notes(track: TrackRef, slot: Slot = None, arrangement_index: ArrIndex = None,
                       at: At = None, ids: list[int] | None = None, low_pitch: PitchArg = None,
                       high_pitch: PitchArg = None, from_beat: float | None = None,
                       to_beat: float | None = None) -> str:
    """Remove notes by id, or every note in a pitch and/or time range. With neither, all notes go."""
    params = clip_args(track, slot, arrangement_index, at)
    params.update({"ids": ids, "low_pitch": low_pitch, "high_pitch": high_pitch,
                   "from_beat": from_beat, "to_beat": to_beat})
    return dump(await call("remove_notes", params))


@tool()
async def update_notes(track: TrackRef, notes: list[NoteChange], slot: Slot = None,
                       arrangement_index: ArrIndex = None, at: At = None) -> str:
    """Change existing notes by id (from get_notes): pitch, start, duration, velocity, mute,
    probability, velocity_deviation. Fields left out stay as they are."""
    params = clip_args(track, slot, arrangement_index, at)
    params["notes"] = [n.model_dump(exclude_none=True) for n in notes]
    return dump(await call("update_notes", params))


@tool()
async def transform_notes(track: TrackRef, slot: Slot = None, arrangement_index: ArrIndex = None,
                          at: At = None, low_pitch: PitchArg = None, high_pitch: PitchArg = None,
                          from_beat: float | None = None, to_beat: float | None = None,
                          transpose: int = 0, shift: float = 0.0,
                          stretch: Annotated[float, Field(gt=0)] = 1.0,
                          duration_scale: Annotated[float, Field(gt=0)] = 1.0,
                          quantize: Annotated[float | None, Field(gt=0)] = None,
                          quantize_strength: Annotated[float, Field(ge=0, le=1)] = 1.0,
                          velocity: Annotated[float | None, Field(ge=1, le=127)] = None,
                          velocity_scale: float = 1.0, velocity_add: float = 0.0,
                          humanize_timing: Annotated[float, Field(ge=0)] = 0.0,
                          humanize_velocity: Annotated[float, Field(ge=0)] = 0.0,
                          seed: int | None = None) -> str:
    """Edit many notes at once: all of a clip's notes, or those in a pitch and/or time range.
    transpose in semitones; shift in beats; stretch scales times and lengths from from_beat (or 0);
    duration_scale shortens or lengthens notes; quantize snaps starts to a grid in beats (0.25 =
    16ths) by quantize_strength; velocity sets it, velocity_scale/velocity_add adjust it;
    humanize_timing and humanize_velocity add random offsets up to that size (seed repeats them).
    Applied in that order."""
    where = clip_args(track, slot, arrangement_index, at)
    query = dict(where, low_pitch=low_pitch, high_pitch=high_pitch, from_beat=from_beat,
                 to_beat=to_beat)
    got = await call("get_notes", query)
    anchor = from_beat if from_beat is not None else 0.0
    rng = random.Random(seed)
    changes, skipped = [], []
    for n in got["notes"]:
        start, dur, vel = n["start"], n["duration"], n["velocity"]
        pitch = n["pitch"] + transpose
        if not 0 <= pitch <= 127:
            skipped.append(n["id"])
            continue
        if stretch != 1.0:
            start = anchor + (start - anchor) * stretch
            dur *= stretch
        dur *= duration_scale
        start += shift
        if quantize:
            start += (round(start / quantize) * quantize - start) * quantize_strength
        if humanize_timing:
            start += rng.uniform(-humanize_timing, humanize_timing)
        if velocity is not None:
            vel = velocity
        vel = vel * velocity_scale + velocity_add
        if humanize_velocity:
            vel += rng.uniform(-humanize_velocity, humanize_velocity)
        changes.append({"id": n["id"], "pitch": pitch, "start": round(max(0.0, start), 6),
                        "duration": round(max(0.001, dur), 6),
                        "velocity": round(min(127.0, max(1.0, vel)), 2)})
    result: dict[str, Any] = {"matched": len(got["notes"]), "changed": 0}
    if changes:
        res = await call("update_notes", dict(where, notes=changes))
        result["changed"] = res.get("updated", 0)
    if skipped:
        result["skipped_out_of_range"] = skipped
    info = await call("get_clip", where)
    result["notes_in_clip"] = info.get("note_count")
    if result["notes_in_clip"] is not None and result["notes_in_clip"] < got["count"]:
        result["warning"] = "Live merged some notes that now overlap at the same pitch"
    return dump(result)


STEP_REST = set("-.0")
STEP_HOLD = set("=_")
STEP_IGNORE = set(" |")
PITCH_LITERAL = re.compile(r"^\s*(-?\d+|[A-Ga-g][#b]?-?\d+)\s*$")


@tool()
async def add_step_pattern(track: TrackRef,
                           rows: Annotated[dict[str, str], Field(
                               description="Pitch (number, name like 'C1', or drum pad name like "
                                           "'kick') -> step string")],
                           slot: Slot = None, arrangement_index: ArrIndex = None, at: At = None,
                           step: Annotated[float, Field(gt=0)] = 0.25, start: float = 0.0,
                           velocity: Annotated[int, Field(ge=1, le=127)] = 100,
                           accent_velocity: Annotated[int, Field(ge=1, le=127)] = 120,
                           ghost_velocity: Annotated[int, Field(ge=1, le=127)] = 50,
                           gate: Annotated[float, Field(gt=0, le=1)] = 0.9,
                           swing: Annotated[float, Field(ge=0, le=0.75)] = 0.0,
                           replace: bool = False, extend_clip: bool = True) -> str:
    """Write a step-sequencer pattern; the quickest way to program drums, also fine for bass.
    Each step string uses: x hit, X accent, o ghost, 1-9 velocity levels, - or . rest,
    = or _ hold the previous note one more step; spaces and | are ignored. step is the step
    length in beats (0.25 = 16ths), start offsets the pattern in the clip, gate is the note length
    as a fraction of a step, swing delays every second step by that fraction of a step (0.1-0.3 for
    a shuffle). Drum pad names match the track's Drum Rack (the lowest matching pad wins). An empty
    Session slot gets a new clip as long as the pattern.
    Example: {"kick": "x---x---x---x---", "snare": "----x-------x---", "F#1": "x-x-x-x-x-x-x-xo"}"""
    pad_cache: list[dict] | None = None
    used: dict[str, str] = {}
    notes: list[dict] = []
    longest = 0
    for key, pattern in rows.items():
        if PITCH_LITERAL.match(key):
            pitch: int | str = int(key) if re.fullmatch(r"\s*-?\d+\s*", key) else key.strip()
        else:
            if pad_cache is None:
                pads = await call("get_drum_pads", {"track": track})
                pad_cache = pads["drum_racks"][0]["pads"]
            low = key.strip().lower()
            hits = [p for p in pad_cache if p["name"].lower() == low] or \
                   [p for p in pad_cache if low in p["name"].lower()]
            if not hits:
                raise ToolError("no drum pad matches %r. Pads: %s" % (key, ", ".join(
                    "%s=%s" % (p["note_name"], p["name"]) for p in pad_cache)))
            hit = min(hits, key=lambda p: p["note"])
            pitch = hit["note"]
            used[key] = "%s %s" % (hit["note_name"], hit["name"])
        chars = [c for c in pattern if c not in STEP_IGNORE]
        longest = max(longest, len(chars))
        i = 0
        while i < len(chars):
            c = chars[i]
            if c in STEP_REST or c in STEP_HOLD:
                i += 1
                continue
            if c == "x":
                vel = velocity
            elif c == "X":
                vel = accent_velocity
            elif c == "o":
                vel = ghost_velocity
            elif c.isdigit():
                vel = max(1, round(127 * int(c) / 9))
            else:
                raise ToolError("row %r: unknown step %r (use x X o 1-9 - . = _)" % (key, c))
            j = i + 1
            while j < len(chars) and chars[j] in STEP_HOLD:
                j += 1
            delay = swing * step if i % 2 else 0.0
            notes.append({"pitch": pitch, "start": round(start + i * step + delay, 6),
                          "duration": round((j - i - 1 + gate) * step, 6), "velocity": vel})
            i = j
    where = clip_args(track, slot, arrangement_index, at)
    try:
        result = await call("add_notes", dict(where, notes=notes, replace=replace,
                                              extend_clip=extend_clip))
    except ToolError as e:
        if slot is None or "is empty" not in str(e):
            raise
        result = await call("create_clip", {"track": track, "slot": slot,
                                            "length": start + longest * step, "notes": notes,
                                            "extend_clip": extend_clip})
        result["created_clip"] = True
    if used:
        result["pads"] = used
    return dump(result)


# ------------------------------------------------------------------ devices & browser

@tool(read_only=True)
async def get_device(track: TrackRef, device: DeviceRef = None, chain: Chain = None,
                     chain_device: ChainDevice = None, pad: Pad = None, pad_device: PadDevice = None,
                     filter: str | None = None, limit: int = 200) -> str:
    """A device's parameters (index, name, value, min, max, display text, options for list
    parameters), its rack chains or drum pads, and its presets. Reach inside racks with
    chain/chain_device or pad/pad_device. filter keeps parameters whose name contains it."""
    params = device_args(track, device, chain, chain_device, pad, pad_device)
    params.update({"filter": filter, "limit": limit})
    return dump(await call("get_device", params))


@tool()
async def set_device_parameters(track: TrackRef, changes: list[ParamChange], device: DeviceRef = None,
                                chain: Chain = None, chain_device: ChainDevice = None,
                                pad: Pad = None, pad_device: PadDevice = None) -> str:
    """Set device parameters. Give each change one of: value (raw), normalized (0-1),
    display_value (as Live shows it: '-6 dB', '800 Hz', '2.5 kHz', '120 ms', '25L'), or option (a
    list parameter's choice, like 'Saw'). Look the names up with get_device first."""
    params = device_args(track, device, chain, chain_device, pad, pad_device)
    params["changes"] = [c.model_dump(exclude_none=True) for c in changes]
    return dump(await call("set_device_parameters", params))


@tool()
async def set_device(track: TrackRef, device: DeviceRef = None, chain: Chain = None,
                     chain_device: ChainDevice = None, pad: Pad = None, pad_device: PadDevice = None,
                     on: bool | None = None, name: str | None = None,
                     preset: int | None = None) -> str:
    """Turn a device on or off, rename it, or pick one of its presets by index (see get_device)."""
    params = device_args(track, device, chain, chain_device, pad, pad_device)
    params.update({"on": on, "name": name, "preset": preset})
    return dump(await call("set_device", params))


@tool()
async def delete_device(track: TrackRef, device: int | str) -> str:
    """Remove a device from a track's chain."""
    return dump(await call("delete_device", {"track": track, "device": device}))


@tool()
async def insert_device(track: TrackRef, name: str, index: int | None = None) -> str:
    """Insert one of Live's built-in devices by name, with default settings: e.g. Drift, Operator,
    Wavetable, Meld, Analog, Simpler, Drum Rack, Instrument Rack, EQ Eight, Compressor,
    Glue Compressor, Reverb, Delay, Echo, Auto Filter, Saturator, Chorus-Ensemble, Utility,
    Arpeggiator, Chord, Scale. index is the position in the chain (default: the end). Use
    load_device for presets, kits, samples and plug-ins."""
    return dump(await call("insert_device", {"track": track, "name": name, "index": index}))


@tool(read_only=True)
async def get_drum_pads(track: TrackRef) -> str:
    """Note number and name of every loaded pad in the track's Drum Rack, including a Drum Rack
    nested inside another rack."""
    return dump(await call("get_drum_pads", {"track": track}))


@tool(read_only=True)
async def browser_search(query: str, categories: list[str] | None = None, limit: int = 20,
                         loadable_only: bool = True, max_depth: int = 6,
                         time_budget: float = 4.0) -> str:
    """Search Live's browser for words in an item's path, e.g. 'kit', 'bass', 'pad warm',
    'reverb', '808'. categories defaults to instruments, sounds, drums, audio_effects and
    midi_effects; others are max_for_live, plugins, clips, samples, grooves, packs, user_library,
    current_project. Returns names, paths and uris for load_device. Raise time_budget (seconds)
    when 'truncated' is true."""
    return dump(await call("browser_search", {
        "query": query, "categories": categories, "limit": limit, "loadable_only": loadable_only,
        "max_depth": max_depth, "time_budget": time_budget}, timeout=time_budget + 30))


@tool(read_only=True)
async def browser_list(path: str = "", offset: int = 0, limit: int = 200) -> str:
    """List a browser folder: '' for the categories, then e.g. 'drums', 'sounds/Bass',
    'instruments/Operator', 'audio_effects/Reverb'."""
    return dump(await call("browser_list", {"path": path, "offset": offset, "limit": limit}))


@tool()
async def load_device(track: TrackRef, uri: str | None = None, path: str | None = None,
                      query: str | None = None, categories: list[str] | None = None,
                      after_device: DeviceRef = None, pad: PitchArg = None) -> str:
    """Load a browser item onto a track, as double-clicking it in Live does: an instrument, preset
    or drum kit replaces the track's instrument; an effect goes after after_device (default: the
    last device). Give a uri from browser_search (best), a browser path, or a query (loads the best
    match). pad ('C1' or 36) loads the item into that pad of the track's Drum Rack."""
    return dump(await call("load_device", {
        "track": track, "uri": uri, "path": path, "query": query, "categories": categories,
        "after_device": after_device, "pad": pad}, timeout=60))


# ------------------------------------------------------------------ automation, meters, view

@tool()
async def set_envelope(track: TrackRef,
                       points: Annotated[list[list[float]], Field(
                           description="[beat, value] pairs; beats from the clip start")],
                       slot: Slot = None, arrangement_index: ArrIndex = None, at: At = None,
                       target: Annotated[str | None, Field(
                           description="'volume', 'pan' or 'send:A'; or use device + parameter")] = None,
                       device: DeviceRef = None, parameter: int | str | None = None,
                       chain: Chain = None, chain_device: ChainDevice = None, pad: Pad = None,
                       pad_device: PadDevice = None, normalized: bool = False,
                       shape: Literal["ramp", "step"] = "ramp", resolution: float = 0.0625,
                       clear: bool = True) -> str:
    """Write clip automation for a mixer or device parameter, in a Session clip (Live's API can't
    write envelopes into Arrangement clips or lanes). Values are the parameter's raw values
    (track volume: 0.85 is 0 dB, 1.0 is +6 dB; pan -1 to 1) unless normalized=True (0-1 of the
    range). ramp draws lines between points in steps of resolution beats; step holds each value
    until the next point. clear=True replaces the existing envelope."""
    params = clip_args(track, slot, arrangement_index, at)
    params.update({"points": points, "target": target, "device": device, "parameter": parameter,
                   "chain": chain, "chain_device": chain_device, "pad": pad,
                   "pad_device": pad_device, "normalized": normalized, "shape": shape,
                   "resolution": resolution, "clear": clear})
    return dump(await call("set_envelope", params))


@tool()
async def clear_envelope(track: TrackRef, slot: Slot = None, arrangement_index: ArrIndex = None,
                         at: At = None, target: str | None = None, device: DeviceRef = None,
                         parameter: int | str | None = None) -> str:
    """Clear one automation envelope in a clip (target, or device + parameter), or all of them."""
    params = clip_args(track, slot, arrangement_index, at)
    params.update({"target": target, "device": device, "parameter": parameter})
    return dump(await call("clear_envelope", params))


def _peak(a: dict | None, b: dict | None) -> dict | None:
    if a is None or b is None:
        return b or a
    return dict(b, left=max(a.get("left") or 0, b.get("left") or 0),
                right=max(a.get("right") or 0, b.get("right") or 0))


@tool(read_only=True)
async def get_meters(samples: Annotated[int, Field(ge=1, le=50)] = 5,
                     interval: Annotated[float, Field(ge=0.02, le=1)] = 0.1) -> str:
    """Output levels of every track, return and the master (0 silent to 1 full scale), as the peak
    over `samples` readings `interval` seconds apart. Use while playing to check what is heard."""
    peak: dict | None = None
    for k in range(samples):
        m = await call("get_meters")
        if peak is None:
            peak = m
        else:
            merged = dict(m, master=_peak(peak.get("master"), m.get("master")))
            for key in ("tracks", "returns"):
                prev = {t["track"]: t for t in peak.get(key, [])}
                merged[key] = [_peak(prev.get(t["track"]), t) for t in m.get(key, [])]
            peak = merged
        if k < samples - 1:
            await anyio.sleep(interval)
    return dump(peak)


@tool()
async def show(view: Literal["session", "arrangement", "clip", "devices", "browser", "detail"] | None = None,
               track: OptTrack = None, slot: Slot = None, device: DeviceRef = None,
               scene: OptScene = None) -> str:
    """Show something in Live's window: switch the view, select a track, a clip slot (opens its
    clip in the detail view), a device or a scene."""
    return dump(await call("show", {"view": view, "track": track, "slot": slot, "device": device,
                                    "scene": scene}))


# ------------------------------------------------------------------ batching & debugging

@tool()
async def run_batch(commands: list[BatchCommand], stop_on_error: bool = True) -> str:
    """Run several commands in one round trip to Live, in order. cmd is any tool name of this
    server except run_batch, add_step_pattern and transform_notes, and params are that tool's
    arguments. Each command makes its own undo steps. Returns each command's result or error."""
    payload = [{"cmd": c.cmd, "params": c.params} for c in commands]
    return dump(await call("batch", {"commands": payload, "stop_on_error": stop_on_error},
                           timeout=120))


@tool(read_only=True)
async def inspect(path: str = "song", values: bool = False) -> str:
    """For debugging and for features no tool covers: list the Live Object Model members at a path,
    e.g. 'song', 'song.view', 'track:0', 'track:0.devices.0', 'master', 'live.Clip.Clip'.
    values=True also reads simple property values. Read-only."""
    return dump(await call("inspect", {"path": path, "values": values}))


def _compact_schemas() -> None:
    """Drop pydantic's auto-generated 'title' fields: they repeat the property names and only
    cost context tokens."""
    def strip(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("title"), str):
                del node["title"]
            for value in node.values():
                strip(value)
        elif isinstance(node, list):
            for value in node:
                strip(value)

    try:
        for t in mcp._tool_manager.list_tools():
            strip(t.parameters)
    except AttributeError:
        pass  # a future SDK may store tools differently; the schemas still work as they are


_compact_schemas()


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
