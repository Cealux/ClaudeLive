"""Commands for the ClaudeLive Remote Script.

Each @command function runs on Live's main thread and takes (ctx, params),
where params is the request's JSON object. Raise UserError for problems with
the request; other exceptions go back to the caller with a traceback.

Units: times and lengths are in beats (quarter notes). Pitches are MIDI note
numbers, and Live names 60 "C3". After editing this file, copy it into the
User Library and send the "reload" command; no Live restart is needed.
"""
import math
import os
import re
import sys
import time
from collections import deque

import Live

COMMANDS = {}
BIG = 16384.0  # beats; "everything" in note-range queries
LETTERS = "ABCDEFGHIJKL"
NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
_LETTER_PC = {"c": 0, "d": 2, "e": 4, "f": 5, "g": 7, "a": 9, "b": 11}
_PITCH_CLASS = {"c": 0, "b#": 0, "c#": 1, "db": 1, "d": 2, "d#": 3, "eb": 3, "e": 4, "fb": 4,
                "e#": 5, "f": 5, "f#": 6, "gb": 6, "g": 7, "g#": 8, "ab": 8, "a": 9, "a#": 10,
                "bb": 10, "b": 11, "cb": 11}
QUANTIZATIONS = ("none", "8 bars", "4 bars", "2 bars", "1 bar", "1/2", "1/2t", "1/4", "1/4t",
                 "1/8", "1/8t", "1/16", "1/16t", "1/32")
LAUNCH_MODES = ("trigger", "gate", "toggle", "repeat")
MONITORING = ("in", "auto", "off")
DEVICE_TYPES = {0: "undefined", 1: "instrument", 2: "audio_effect", 4: "midi_effect"}
VIEWS = {"session": "Session", "arrangement": "Arranger", "arranger": "Arranger",
         "clip": "Detail/Clip", "devices": "Detail/DeviceChain", "device": "Detail/DeviceChain",
         "browser": "Browser", "detail": "Detail"}
COLORS = {"red": 0xE53935, "orange": 0xFB8C00, "yellow": 0xFDD835, "lime": 0xC0CA33,
          "green": 0x43A047, "teal": 0x00897B, "cyan": 0x00ACC1, "blue": 0x1E88E5,
          "indigo": 0x3949AB, "purple": 0x8E24AA, "pink": 0xD81B60, "brown": 0x6D4C41,
          "grey": 0x9E9E9E, "gray": 0x9E9E9E, "white": 0xFFFFFF}
BROWSER_ROOTS = ("sounds", "drums", "instruments", "audio_effects", "midi_effects",
                 "max_for_live", "plugins", "clips", "samples", "grooves", "packs",
                 "user_library", "current_project")
DEFAULT_SEARCH = ("instruments", "sounds", "drums", "audio_effects", "midi_effects")


class UserError(Exception):
    """A problem with the request; reported without a traceback."""


def command(fn):
    COMMANDS[fn.__name__] = fn
    return fn


def dispatch(ctx, cmd, params):
    fn = COMMANDS.get(cmd) if isinstance(cmd, str) else None
    if fn is None:
        raise UserError("unknown command %r. Known: %s" % (cmd, ", ".join(sorted(COMMANDS))))
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise UserError("params must be a JSON object")
    return fn(ctx, params)


class Context(object):
    def __init__(self, surface, script_version):
        self.surface = surface
        self.script_version = script_version
        self.browser_items = {}  # uri -> BrowserItem seen in earlier searches

    @property
    def app(self):
        return Live.Application.get_application()

    @property
    def song(self):
        return self.app.get_document()

    @property
    def browser(self):
        return self.app.browser

    def remember(self, item):
        if len(self.browser_items) > 20000:
            self.browser_items.clear()
        try:
            self.browser_items[item.uri] = item
        except Exception:
            pass


# =================================================================== values

def num(x, digits=4):
    """Round for JSON; None for NaN/inf; whole numbers come back as ints."""
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(x) or math.isinf(x):
        return None
    x = round(x, digits)
    return int(x) if x == int(x) else x


def clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


_KIND_NAMES = {bool: "true or false", int: "a whole number", float: "a number",
               str: "a string", list: "a list", dict: "an object"}


def as_type(value, kind, key):
    if kind is bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        if isinstance(value, str):
            s = value.strip().lower()
            if s in ("true", "yes", "on", "1"):
                return True
            if s in ("false", "no", "off", "0"):
                return False
    elif kind is int:
        if not isinstance(value, bool):
            try:
                f = float(value)
                if f == int(f):
                    return int(f)
            except (TypeError, ValueError, OverflowError):
                pass
    elif kind is float:
        if not isinstance(value, bool):
            try:
                f = float(value)
                if not (math.isnan(f) or math.isinf(f)):
                    return f
            except (TypeError, ValueError):
                pass
    elif kind is str:
        if isinstance(value, str):
            return value
    elif kind is list:
        if isinstance(value, (list, tuple)):
            return list(value)
    elif kind is dict:
        if isinstance(value, dict):
            return value
    else:
        return value
    raise UserError("%r should be %s, got %r" % (key, _KIND_NAMES.get(kind, kind.__name__), value))


def need(params, key, kind=None):
    if params.get(key) is None:
        raise UserError("missing %r" % key)
    return as_type(params[key], kind, key) if kind else params[key]


def opt(params, key, default=None, kind=None):
    value = params.get(key)
    if value is None:
        return default
    return as_type(value, kind, key) if kind else value


def note_name(pitch):
    """Live's naming: 60 is C3."""
    pitch = int(pitch)
    return "%s%d" % (NOTE_NAMES[pitch % 12], pitch // 12 - 2)


def parse_pitch(value, key="pitch"):
    if isinstance(value, bool) or value is None:
        raise UserError("%s: expected a MIDI note number or a name like 'C3', got %r" % (key, value))
    if isinstance(value, (int, float)):
        pitch = int(value)
    elif isinstance(value, str) and re.match(r"^\s*-?\d+\s*$", value):
        pitch = int(value)
    elif isinstance(value, str):
        m = re.match(r"^\s*([A-Ga-g])([#b]?)(-?\d+)\s*$", value)
        if not m:
            raise UserError("%s: %r is not a MIDI note number or a name like 'C3' (60 = C3 in Live)"
                            % (key, value))
        acc = {"": 0, "#": 1, "b": -1}[m.group(2)]
        pitch = (int(m.group(3)) + 2) * 12 + _LETTER_PC[m.group(1).lower()] + acc
    else:
        raise UserError("%s: expected a MIDI note number or a name like 'C3', got %r" % (key, value))
    if not 0 <= pitch <= 127:
        raise UserError("%s out of range 0-127: %r" % (key, value))
    return pitch


def pitch_class(value, key="root_note"):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value) % 12
    if isinstance(value, str) and value.strip().lower() in _PITCH_CLASS:
        return _PITCH_CLASS[value.strip().lower()]
    raise UserError("%s should be a note name like 'C', 'F#', 'Bb', or 0-11" % key)


def parse_color(value):
    if isinstance(value, int) and not isinstance(value, bool):
        return value & 0xFFFFFF
    if isinstance(value, str):
        s = value.strip()
        if s.lower() in COLORS:
            return COLORS[s.lower()]
        s = s.lstrip("#")
        if re.match(r"^[0-9a-fA-F]{6}$", s):
            return int(s, 16)
    raise UserError("color should be '#RRGGBB' or one of: %s" % ", ".join(sorted(COLORS)))


def hexcolor(c):
    try:
        return "#%06X" % (int(c) & 0xFFFFFF)
    except Exception:
        return None


def live_version(ctx):
    app = ctx.app
    try:
        return "%d.%d.%d" % (app.get_major_version(), app.get_minor_version(),
                             app.get_bugfix_version())
    except Exception:
        return "unknown"


def bar_length(ctx):
    song = ctx.song
    return 4.0 * song.signature_numerator / song.signature_denominator


def quant_name(q):
    try:
        return QUANTIZATIONS[int(q)]
    except Exception:
        return str(q)


def quant_value(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        idx = int(value)
    else:
        s = str(value).strip().lower().replace(" ", "").replace("bars", "bar")
        names = [q.replace(" ", "").replace("bars", "bar") for q in QUANTIZATIONS]
        if s in ("off", "no", "0"):
            s = "none"
        if s == "bar":
            s = "1bar"
        if s not in names:
            raise UserError("launch_quantization should be one of: %s" % ", ".join(QUANTIZATIONS))
        idx = names.index(s)
    if not 0 <= idx < len(QUANTIZATIONS):
        raise UserError("launch_quantization index out of range")
    values = getattr(Live.Song.Quantization, "values", None)
    return values[idx] if values else idx


def param_display(p):
    try:
        return p.str_for_value(p.value)
    except Exception:
        try:
            return str(p)
        except Exception:
            return None


# ================================================================== tracks

def _track_by_index(song, i):
    tracks = list(song.tracks)
    n = len(tracks)
    if i < 0:
        i += n
    if not 0 <= i < n:
        raise UserError("track index %s is out of range: the set has %d tracks (0-%d)"
                        % (i, n, n - 1))
    return tracks[i]


def _return_by_ref(song, s):
    rets = list(song.return_tracks)
    if s.isdigit():
        i = int(s)
    elif len(s) == 1 and s.upper() in LETTERS:
        i = LETTERS.index(s.upper())
    else:
        raise UserError("bad return track reference %r" % s)
    if not 0 <= i < len(rets):
        raise UserError("return track %s doesn't exist (the set has %d)" % (s.upper(), len(rets)))
    return rets[i]


def track_names(ctx):
    return ", ".join("%d:%s" % (i, t.name) for i, t in enumerate(ctx.song.tracks))


def find_track(ctx, ref):
    song = ctx.song
    if ref is None:
        raise UserError("missing 'track' (an index like 0, a track name, 'return:A' or 'master')")
    if isinstance(ref, bool):
        raise UserError("bad track reference %r" % ref)
    if isinstance(ref, (int, float)):
        return _track_by_index(song, int(ref))
    if not isinstance(ref, str):
        raise UserError("bad track reference %r" % (ref,))
    s = ref.strip()
    low = s.lower()
    if re.match(r"^-?\d+$", s):
        return _track_by_index(song, int(s))
    if low in ("master", "main"):
        return song.master_track
    m = re.match(r"^(?:return|ret)\s*[:#]?\s*([0-9]+|[a-l])$", low)
    if m:
        return _return_by_ref(song, m.group(1))
    candidates = list(song.tracks) + list(song.return_tracks)
    exact = [t for t in candidates if t.name.strip().lower() == low]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise UserError("several tracks are named %r; use the track index" % s)
    partial = [t for t in candidates if low in t.name.lower()]
    if len(partial) == 1:
        return partial[0]
    if partial:
        raise UserError("%r matches several tracks; use the index. Tracks: %s" % (s, track_names(ctx)))
    raise UserError("no track matches %r. Tracks: %s" % (s, track_names(ctx)))


def track_ref(ctx, track):
    song = ctx.song
    for i, t in enumerate(song.tracks):
        if t == track:
            return i
    for i, t in enumerate(song.return_tracks):
        if t == track:
            return "return:%s" % (LETTERS[i] if i < len(LETTERS) else i)
    return "master"


def track_kind(ctx, track):
    song = ctx.song
    if track == song.master_track:
        return "master"
    for t in song.return_tracks:
        if t == track:
            return "return"
    if getattr(track, "is_foldable", False):
        return "group"
    if getattr(track, "has_midi_input", False):
        return "midi"
    return "audio"


def arrangement_clips(track):
    try:
        clips = list(track.arrangement_clips)
    except Exception:
        return []
    clips.sort(key=lambda c: c.start_time)
    return clips


def track_summary(ctx, track, ref=None, clips=True):
    kind = track_kind(ctx, track)
    d = {"ref": track_ref(ctx, track) if ref is None else ref, "name": track.name, "kind": kind}
    if kind != "master":
        d["mute"] = track.mute
        d["solo"] = track.solo
    if getattr(track, "can_be_armed", False):
        d["arm"] = track.arm
    if getattr(track, "is_grouped", False):
        try:
            d["group"] = track.group_track.name
        except Exception:
            pass
    md = track.mixer_device
    d["volume"] = param_display(md.volume)
    d["pan"] = param_display(md.panning)
    d["devices"] = [dev.name for dev in track.devices]
    if clips and kind in ("midi", "audio", "group"):
        out = []
        for i, slot in enumerate(track.clip_slots):
            if slot.has_clip:
                c = slot.clip
                e = {"slot": i, "name": c.name, "length": num(c.length)}
                if c.is_playing:
                    e["playing"] = True
                elif c.is_triggered:
                    e["triggered"] = True
                out.append(e)
        d["clips"] = out
        n_arr = len(arrangement_clips(track))
        if n_arr:
            d["arrangement_clips"] = n_arr
    return d


def ensure_scenes(ctx, count):
    song = ctx.song
    while len(song.scenes) < count:
        song.create_scene(-1)


def find_slot(ctx, track, ref, create_scenes=False):
    kind = track_kind(ctx, track)
    if kind in ("return", "master"):
        raise UserError("%s tracks have no clip slots" % kind)
    i = as_type(ref, int, "slot")
    if i < 0:
        raise UserError("slot must be 0 or more")
    if create_scenes:
        ensure_scenes(ctx, i + 1)
    slots = list(track.clip_slots)
    if i >= len(slots):
        raise UserError("slot %d doesn't exist: the set has %d scenes (slots 0-%d)"
                        % (i, len(slots), len(slots) - 1))
    return i, slots[i]


def find_scene(ctx, ref):
    scenes = list(ctx.song.scenes)
    if ref is None or isinstance(ref, bool):
        raise UserError("missing 'scene' (an index or a scene name)")
    if isinstance(ref, (int, float)) or (isinstance(ref, str) and re.match(r"^-?\d+$", ref.strip())):
        i = int(ref)
        if i < 0:
            i += len(scenes)
        if not 0 <= i < len(scenes):
            raise UserError("scene %s doesn't exist (the set has %d)" % (ref, len(scenes)))
        return i, scenes[i]
    low = str(ref).strip().lower()
    for i, s in enumerate(scenes):
        if s.name.strip().lower() == low:
            return i, s
    raise UserError("no scene named %r" % ref)


def find_clip(ctx, params, need_clip=True):
    """Returns (track, where, slot or None, clip or None)."""
    track = find_track(ctx, params.get("track"))
    ref = track_ref(ctx, track)
    if params.get("slot") is not None:
        i, slot = find_slot(ctx, track, params["slot"])
        where = {"track": ref, "slot": i}
        if not slot.has_clip:
            if need_clip:
                raise UserError("track %r slot %d is empty" % (track.name, i))
            return track, where, slot, None
        return track, where, slot, slot.clip
    if params.get("arrangement_index") is not None:
        clips = arrangement_clips(track)
        i = as_type(params["arrangement_index"], int, "arrangement_index")
        if i < 0:
            i += len(clips)
        if not 0 <= i < len(clips):
            raise UserError("track %r has %d arrangement clips; index %s is out of range"
                            % (track.name, len(clips), params["arrangement_index"]))
        return track, {"track": ref, "arrangement_index": i}, None, clips[i]
    if params.get("at") is not None:
        t = as_type(params["at"], float, "at")
        for i, c in enumerate(arrangement_clips(track)):
            if c.start_time <= t < c.end_time:
                return track, {"track": ref, "arrangement_index": i}, None, c
        raise UserError("no arrangement clip on track %r at beat %s" % (track.name, num(t)))
    raise UserError("say which clip: 'slot' for a Session clip, or 'arrangement_index' or 'at' "
                    "(a beat) for an Arrangement clip")


def clip_info(clip, arrangement=False, detail=False):
    d = {"name": clip.name, "kind": "midi" if clip.is_midi_clip else "audio",
         "length": num(clip.length)}
    if arrangement:
        d["start"] = num(clip.start_time)
        d["end"] = num(clip.end_time)
    d["looping"] = clip.looping
    d["loop"] = [num(clip.loop_start), num(clip.loop_end)]
    if clip.is_playing:
        d["playing"] = True
    if detail:
        d["markers"] = [num(clip.start_marker), num(clip.end_marker)]
        d["color"] = hexcolor(clip.color)
        d["muted"] = clip.muted
        try:
            d["launch_mode"] = LAUNCH_MODES[int(clip.launch_mode)]
        except Exception:
            pass
        if clip.is_midi_clip:
            d["note_count"] = len(note_vector(clip))
        else:
            for attr in ("file_path", "warping", "gain_display_string", "pitch_coarse"):
                try:
                    d[attr] = getattr(clip, attr)
                except Exception:
                    pass
    return d


# =================================================================== notes

def note_vector(clip, lo=0, hi=127, t0=-BIG, t1=BIG):
    return clip.get_notes_extended(lo, hi - lo + 1, t0, t1 - t0)


def note_dict(n):
    d = {"id": n.note_id, "pitch": n.pitch, "name": note_name(n.pitch),
         "start": num(n.start_time, 6), "duration": num(n.duration, 6),
         "velocity": num(n.velocity, 2)}
    if n.mute:
        d["mute"] = True
    prob = getattr(n, "probability", 1.0)
    if prob < 0.9999:
        d["probability"] = num(prob, 3)
    dev = getattr(n, "velocity_deviation", 0.0)
    if dev:
        d["velocity_deviation"] = num(dev, 2)
    rel = getattr(n, "release_velocity", 64)
    if rel != 64:
        d["release_velocity"] = num(rel, 2)
    return d


def make_spec(n, i):
    key = "notes[%d]" % i
    if not isinstance(n, dict):
        raise UserError("%s should be an object like {pitch, start, duration, velocity}" % key)
    pitch = parse_pitch(n.get("pitch"), key + ".pitch")
    start = n.get("start", n.get("start_time"))
    if start is None:
        raise UserError("%s needs 'start' (in beats)" % key)
    start = as_type(start, float, key + ".start")
    duration = as_type(n.get("duration", 0.25), float, key + ".duration")
    if duration <= 0:
        raise UserError("%s.duration must be more than 0" % key)
    velocity = clamp(as_type(n.get("velocity", 100), float, key + ".velocity"), 1.0, 127.0)
    kw = {"pitch": pitch, "start_time": start, "duration": duration, "velocity": velocity,
          "mute": as_type(n.get("mute", False), bool, key + ".mute")}
    if n.get("probability") is not None:
        kw["probability"] = clamp(as_type(n["probability"], float, key + ".probability"), 0.0, 1.0)
    if n.get("velocity_deviation") is not None:
        kw["velocity_deviation"] = clamp(
            as_type(n["velocity_deviation"], float, key + ".velocity_deviation"), -127.0, 127.0)
    if n.get("release_velocity") is not None:
        kw["release_velocity"] = clamp(
            as_type(n["release_velocity"], float, key + ".release_velocity"), 0.0, 127.0)
    return Live.Clip.MidiNoteSpecification(**kw), start, start + duration


def check_notes(params):
    """Validate params['notes'] before anything is created, so bad notes leave no empty clip."""
    notes = params.get("notes")
    if notes is None:
        return
    if not isinstance(notes, (list, tuple)):
        raise UserError("'notes' should be a list of {pitch, start, duration, velocity}")
    for i, n in enumerate(notes):
        make_spec(n, i)


def set_clip_end(clip, end):
    for attrs in (("end_marker", "loop_end"), ("loop_end", "end_marker")):
        for attr in attrs:
            try:
                setattr(clip, attr, end)
            except Exception:
                pass


def write_notes(ctx, clip, notes, replace=False, extend=False):
    if not clip.is_midi_clip:
        raise UserError("that's an audio clip; notes need a MIDI clip")
    if not isinstance(notes, (list, tuple)):
        raise UserError("'notes' should be a list")
    specs, spans = [], []
    for i, n in enumerate(notes):
        spec, s, e = make_spec(n, i)
        specs.append(spec)
        spans.append((s, e))
    if replace:
        clip.remove_notes_extended(0, 128, -BIG, 2 * BIG)
    before = len(note_vector(clip))
    if specs:
        clip.add_new_notes(tuple(specs))
    after = len(note_vector(clip))
    result = {"requested": len(specs), "added": after - before, "notes_in_clip": after}
    warnings = []
    if after - before != len(specs):
        warnings.append("Live kept %d of %d new notes: notes of the same pitch that start "
                        "together or overlap get merged" % (after - before, len(specs)))
    lo = clip.loop_start if clip.looping else clip.start_marker
    hi = clip.loop_end if clip.looping else clip.end_marker
    # A note that starts inside the clip plays even if its tail runs past the end, so only
    # notes starting at or after the end make the clip longer (to whole bars, tails included).
    late_ends = [e for s, e in spans if s >= hi]
    if extend and late_ends:
        bar = bar_length(ctx)
        new_end = math.ceil(max(late_ends) / bar - 1e-6) * bar
        set_clip_end(clip, new_end)
        hi = clip.loop_end if clip.looping else clip.end_marker
        result["clip_extended_to"] = num(hi)
    outside = [s for s, _e in spans if s < lo or s >= hi]
    if outside:
        warnings.append("%d notes start outside the clip's playing region (%s-%s) and won't be "
                        "heard; use extend_clip or move the loop" % (len(outside), num(lo), num(hi)))
    if warnings:
        result["warnings"] = warnings
    return result


# ================================================================= devices

def find_device_in(devices, ref, where):
    devs = list(devices)
    if not devs:
        raise UserError("%s has no devices" % where)
    names = ", ".join("%d:%s" % (i, d.name) for i, d in enumerate(devs))
    if ref is None:
        if len(devs) == 1:
            return 0, devs[0]
        raise UserError("say which device on %s: %s" % (where, names))
    if isinstance(ref, (int, float)) and not isinstance(ref, bool) or (
            isinstance(ref, str) and re.match(r"^-?\d+$", ref.strip())):
        i = int(ref)
        if i < 0:
            i += len(devs)
        if not 0 <= i < len(devs):
            raise UserError("device %s doesn't exist on %s. Devices: %s" % (ref, where, names))
        return i, devs[i]
    low = str(ref).strip().lower()
    for test in (lambda d: d.name.lower() == low,
                 lambda d: d.class_name.lower() == low,
                 lambda d: getattr(d, "class_display_name", "").lower() == low,
                 lambda d: low in d.name.lower()):
        hits = [(i, d) for i, d in enumerate(devs) if test(d)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise UserError("%r matches several devices on %s; use the index. Devices: %s"
                            % (ref, where, names))
    raise UserError("no device %r on %s. Devices: %s" % (ref, where, names))


def find_pad(dev, ref):
    pads = [p for p in dev.drum_pads if len(p.chains)]
    if isinstance(ref, str) and not re.match(r"^\s*[A-Ga-g][#b]?-?\d+\s*$|^\s*\d+\s*$", ref):
        low = ref.strip().lower()
        hits = [p for p in pads if low in p.name.lower()]
        if len(hits) == 1:
            return hits[0]
        raise UserError("pad %r: %s. Loaded pads: %s" % (
            ref, "several match" if hits else "no match",
            ", ".join("%s=%s" % (note_name(p.note), p.name) for p in pads)))
    note = parse_pitch(ref, "pad")
    for p in pads:
        if p.note == note:
            return p
    raise UserError("pad %s is empty" % note_name(note))


def find_drum_racks(devices, where="", depth=0):
    """Drum Racks anywhere in a device list, including inside other racks' chains."""
    found = []
    for i, dev in enumerate(devices):
        here = "%sdevice %d" % (where, i)
        if getattr(dev, "can_have_drum_pads", False):
            found.append((here, dev))
        elif getattr(dev, "can_have_chains", False) and depth < 4:
            for k, chain in enumerate(dev.chains):
                found.extend(find_drum_racks(chain.devices, "%s > chain %d > " % (here, k), depth + 1))
    return found


def pad_list(drum):
    return [{"note": p.note, "note_name": note_name(p.note), "name": p.name}
            for p in drum.drum_pads if len(p.chains)]


def resolve_device(ctx, params):
    """Device from track + device (+ chain/chain_device or pad/pad_device for racks)."""
    track = find_track(ctx, params.get("track"))
    i, dev = find_device_in(track.devices, params.get("device"), "track %r" % track.name)
    if params.get("chain") is not None:
        if not getattr(dev, "can_have_chains", False):
            raise UserError("%r is not a rack" % dev.name)
        chains = list(dev.chains)
        ref = params["chain"]
        if isinstance(ref, (int, float)) and not isinstance(ref, bool):
            if not 0 <= int(ref) < len(chains):
                raise UserError("%r has %d chains" % (dev.name, len(chains)))
            chain = chains[int(ref)]
        else:
            hits = [c for c in chains if str(ref).lower() in c.name.lower()]
            if len(hits) != 1:
                raise UserError("chain %r: %s. Chains: %s" % (
                    ref, "several match" if hits else "no match",
                    ", ".join(c.name for c in chains)))
            chain = hits[0]
        i, dev = find_device_in(chain.devices, params.get("chain_device", 0), "chain %r" % chain.name)
    elif params.get("pad") is not None:
        if not getattr(dev, "can_have_drum_pads", False):
            raise UserError("%r is not a Drum Rack" % dev.name)
        pad = find_pad(dev, params["pad"])
        i, dev = find_device_in(pad.chains[0].devices, params.get("pad_device", 0), "pad %r" % pad.name)
    return track, i, dev


def find_param(dev, ref):
    ps = list(dev.parameters)
    if ref is None:
        raise UserError("missing 'parameter'")
    if isinstance(ref, (int, float)) and not isinstance(ref, bool):
        i = int(ref)
        if not 0 <= i < len(ps):
            raise UserError("%r has %d parameters" % (dev.name, len(ps)))
        return i, ps[i]
    low = str(ref).strip().lower()
    for test in (lambda p: p.name.lower() == low,
                 lambda p: getattr(p, "original_name", "").lower() == low,
                 lambda p: low in p.name.lower()):
        hits = [(i, p) for i, p in enumerate(ps) if test(p)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise UserError("parameter %r is ambiguous on %r: %s" % (
                ref, dev.name, ", ".join(p.name for _, p in hits[:20])))
    raise UserError("no parameter %r on %r. Parameters: %s" % (
        ref, dev.name, ", ".join(p.name for p in ps[:80])))


def param_info(p, index):
    d = {"index": index, "name": p.name, "value": num(p.value, 6), "min": num(p.min, 6),
         "max": num(p.max, 6), "display": param_display(p)}
    if p.is_quantized:
        try:
            items = list(p.value_items)
            if items:
                d["options"] = items
        except Exception:
            pass
    if not p.is_enabled:
        d["enabled"] = False
    return d


_NUM_RE = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?")


def parse_display(s):
    """Turn a parameter display string ('-12.0 dB', '2.50 kHz', '25L', '120 ms') into a number.

    Frequencies come back in Hz, times in ms, pans as -50 (50L) .. 50 (50R)."""
    if s is None:
        return None
    low = str(s).strip().lower()
    if "inf" in low:
        return float("-inf") if "-" in low else float("inf")
    if low == "c":
        return 0.0
    m = re.match(r"^([-+]?\d+(?:\.\d+)?)\s*([lr])$", low)
    if m:
        v = float(m.group(1))
        return -v if m.group(2) == "l" else v
    m = _NUM_RE.search(low)
    if not m:
        return None
    v = float(m.group(0))
    unit = low[m.end():].strip()
    if unit.startswith("khz"):
        v *= 1000.0
    elif unit.startswith("ms"):
        pass
    elif unit.startswith("s") and not unit.startswith("st") and not unit.startswith("smp"):
        v *= 1000.0
    return v


def value_for_display(p, target):
    t = parse_display(target) if isinstance(target, str) else as_type(target, float, "display_value")
    if t is None:
        raise UserError("can't read a number from display_value %r" % (target,))

    def f(v):
        return parse_display(p.str_for_value(v))

    lo, hi = float(p.min), float(p.max)
    flo, fhi = f(lo), f(hi)
    if flo is None or fhi is None:
        raise UserError("%r doesn't show a number; set it with value or normalized" % p.name)
    rising = fhi >= flo
    if (t <= flo) if rising else (t >= flo):
        return lo
    if (t >= fhi) if rising else (t <= fhi):
        return hi
    for _ in range(50):
        mid = (lo + hi) / 2.0
        fm = f(mid)
        if fm is None:
            break
        if (fm < t) == rising:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def apply_param_change(p, change):
    if change.get("option") is not None:
        items = list(p.value_items) if p.is_quantized else []
        want = str(change["option"]).strip().lower()
        idx = [i for i, s in enumerate(items) if s.lower() == want]
        if not idx:
            idx = [i for i, s in enumerate(items) if want in s.lower()]
        if len(idx) != 1:
            raise UserError("%r: option %r not found. Options: %s" % (
                p.name, change["option"], ", ".join(items) or "(none - not a list parameter)"))
        v = p.min + idx[0]
    elif change.get("normalized") is not None:
        v = p.min + clamp(as_type(change["normalized"], float, "normalized"), 0.0, 1.0) * (p.max - p.min)
    elif change.get("display_value") is not None:
        v = value_for_display(p, change["display_value"])
    elif change.get("value") is not None:
        v = as_type(change["value"], float, "value")
    else:
        raise UserError("give one of value, normalized, display_value or option for %r" % p.name)
    v = clamp(v, p.min, p.max)
    if p.is_quantized:
        v = float(int(round(v)))
    p.value = v


def device_info(dev, index=None):
    d = {}
    if index is not None:
        d["index"] = index
    d["name"] = dev.name
    d["class"] = dev.class_name
    try:
        d["type"] = DEVICE_TYPES.get(int(dev.type), str(dev.type))
    except Exception:
        pass
    try:
        if not dev.is_active:
            d["on"] = False
    except Exception:
        pass
    if getattr(dev, "can_have_drum_pads", False):
        d["drum_rack"] = True
    elif getattr(dev, "can_have_chains", False):
        try:
            d["chains"] = [c.name for c in dev.chains]
        except Exception:
            pass
    return d


# ================================================================= browser

def _norm(s):
    return re.sub(r"[\s_\-]+", "", str(s).lower())


def browser_roots(ctx):
    b = ctx.browser
    roots = []
    for name in BROWSER_ROOTS:
        try:
            item = getattr(b, name)
        except Exception:
            item = None
        if item is not None:
            roots.append((name, item))
    try:
        for f in b.user_folders:
            roots.append(("folder:" + f.name, f))
    except Exception:
        pass
    return roots


def _root(ctx, name):
    roots = browser_roots(ctx)
    for rname, item in roots:
        if _norm(rname) == _norm(name):
            return rname, item
    raise UserError("unknown browser category %r. Categories: %s" % (name, ", ".join(r for r, _ in roots)))


def resolve_browser_path(ctx, path):
    parts = [p for p in str(path).split("/") if p.strip()]
    if not parts:
        raise UserError("empty browser path")
    rname, item = _root(ctx, parts[0])
    walked = rname
    for part in parts[1:]:
        kids = list(item.children)
        low = part.strip().lower()
        hits = [c for c in kids if c.name.lower() == low]
        if not hits:
            hits = [c for c in kids if c.name.lower().startswith(low)]
        if not hits:
            hits = [c for c in kids if low in c.name.lower()]
        if len(hits) != 1:
            raise UserError("%s: %r %s. Items here: %s" % (
                walked, part, "is ambiguous" if hits else "not found",
                ", ".join(c.name for c in kids[:60])))
        item = hits[0]
        walked += "/" + item.name
    return walked, item


def browser_item_dict(item, path):
    d = {"name": item.name, "path": path, "uri": item.uri}
    if item.is_loadable:
        d["loadable"] = True
    if item.is_folder:
        d["folder"] = True
    if getattr(item, "is_device", False):
        d["device"] = True
    return d


def search_browser(ctx, words, categories, limit, max_depth, budget, loadable_only=True):
    deadline = time.time() + budget
    hits, seen = [], set()
    visited, truncated = 0, False
    for cat in categories:
        rname, root = _root(ctx, cat)
        queue_ = deque([(root, rname, 0)])
        while queue_:
            if time.time() > deadline:
                truncated = True
                break
            item, path, depth = queue_.popleft()
            try:
                kids = list(item.children)
            except Exception:
                continue
            for ch in kids:
                visited += 1
                name = ch.name
                cpath = path + "/" + name
                lname, lpath = name.lower(), cpath.lower()
                if all(w in lpath for w in words) and (ch.is_loadable or not loadable_only):
                    uri = ch.uri
                    if uri not in seen:
                        seen.add(uri)
                        in_name = sum(1 for w in words if w in lname)
                        hits.append(((in_name, -depth, -len(name)), ch, cpath))
                if depth + 1 < max_depth and (ch.is_folder or getattr(ch, "is_device", False)):
                    queue_.append((ch, cpath, depth + 1))
        if truncated:
            break
    hits.sort(key=lambda h: h[0], reverse=True)
    out = []
    for _score, ch, cpath in hits[:limit]:
        ctx.remember(ch)
        out.append((ch, cpath))
    return out, {"matches": len(hits), "visited": visited, "truncated": truncated}


def _categories(params, default=DEFAULT_SEARCH):
    cats = params.get("categories", params.get("category"))
    if cats is None:
        return list(default)
    if isinstance(cats, str):
        cats = [c for c in re.split(r"[,\s]+", cats) if c]
    return list(cats)


def pick_browser_item(ctx, params):
    if params.get("uri"):
        uri = need(params, "uri", str)
        item = ctx.browser_items.get(uri)
        if item is not None:
            return item, uri
        for rname, root in browser_roots(ctx):
            found = _find_uri(root, uri, rname, time.time() + 5.0)
            if found:
                return found
        raise UserError("no browser item with uri %r (search for it again)" % uri)
    if params.get("path"):
        path, item = resolve_browser_path(ctx, params["path"])
        return item, path
    if params.get("query"):
        words = need(params, "query", str).lower().split()
        found, _meta = search_browser(ctx, words, _categories(params), 1,
                                      opt(params, "max_depth", 6, int), 6.0)
        if not found:
            raise UserError("nothing loadable matches %r" % params["query"])
        return found[0]
    raise UserError("give 'query', 'path' (like 'instruments/Drift') or 'uri' from a search")


def _find_uri(root, uri, path, deadline):
    queue_ = deque([(root, path, 0)])
    while queue_ and time.time() < deadline:
        item, p, depth = queue_.popleft()
        try:
            kids = list(item.children)
        except Exception:
            continue
        for ch in kids:
            cp = p + "/" + ch.name
            if ch.uri == uri:
                return ch, cp
            if depth < 6 and (ch.is_folder or getattr(ch, "is_device", False)):
                queue_.append((ch, cp, depth + 1))
    return None


# ================================================================= commands
# ---- info

@command
def ping(ctx, params):
    return {"pong": True, "script_version": ctx.script_version, "live_version": live_version(ctx),
            "python": sys.version.split()[0], "commands": sorted(COMMANDS)}


def key_info(song):
    d = {}
    for attr, out in (("root_note", "root"), ("scale_name", "scale"), ("scale_mode", "scale_mode")):
        try:
            v = getattr(song, attr)
        except Exception:
            continue
        if attr == "root_note":
            v = NOTE_NAMES[int(v) % 12]
        elif attr == "scale_mode":
            v = bool(v)
        d[out] = v
    try:
        d["intervals"] = list(song.scale_intervals)
    except Exception:
        pass
    return d


def scene_info(scene, i):
    d = {"index": i, "name": scene.name}
    enabled = getattr(scene, "tempo_enabled", None)
    tempo = getattr(scene, "tempo", None)
    if enabled or (enabled is None and tempo is not None and tempo > 0):
        d["tempo"] = num(tempo, 3)
    return d


@command
def get_song(ctx, params):
    song, app = ctx.song, ctx.app
    with_clips = opt(params, "clips", True, bool)
    d = {
        "live_version": live_version(ctx),
        "tempo": num(song.tempo, 3),
        "time_signature": "%d/%d" % (song.signature_numerator, song.signature_denominator),
        "key": key_info(song),
        "is_playing": song.is_playing,
        "position_beats": num(song.current_song_time, 3),
        "loop": {"on": song.loop, "start": num(song.loop_start), "length": num(song.loop_length)},
        "metronome": song.metronome,
        "launch_quantization": quant_name(song.clip_trigger_quantization),
    }
    try:
        d["view"] = "session" if app.view.is_view_visible("Session") else "arrangement"
    except Exception:
        pass
    try:
        d["song_length_beats"] = num(song.song_length)
    except Exception:
        pass
    d["tracks"] = [track_summary(ctx, t, i, with_clips) for i, t in enumerate(song.tracks)]
    d["returns"] = [track_summary(ctx, t, "return:%s" % LETTERS[i], False)
                    for i, t in enumerate(song.return_tracks)]
    d["master"] = track_summary(ctx, song.master_track, "master", False)
    d["scenes"] = [scene_info(s, i) for i, s in enumerate(song.scenes)]
    try:
        d["selected_track"] = track_ref(ctx, song.view.selected_track)
    except Exception:
        pass
    return d


@command
def get_track(ctx, params):
    track = find_track(ctx, params.get("track"))
    kind = track_kind(ctx, track)
    d = track_summary(ctx, track, None, clips=False)
    d["devices"] = [device_info(dev, i) for i, dev in enumerate(track.devices)]
    try:
        d["color"] = hexcolor(track.color)
    except Exception:
        pass
    sends = []
    for i, s in enumerate(track.mixer_device.sends):
        sends.append({"return": LETTERS[i] if i < len(LETTERS) else i, "value": param_display(s)})
    if sends:
        d["sends"] = sends
    if kind in ("midi", "audio", "group"):
        d["clips"] = [dict(slot=i, **clip_info(s.clip)) for i, s in enumerate(track.clip_slots)
                      if s.has_clip]
        d["arrangement_clips"] = [dict(arrangement_index=i, **clip_info(c, arrangement=True))
                                  for i, c in enumerate(arrangement_clips(track))]
        try:
            d["input"] = track.input_routing_type.display_name
        except Exception:
            pass
        try:
            d["monitoring"] = MONITORING[int(track.current_monitoring_state)]
        except Exception:
            pass
    try:
        d["output"] = track.output_routing_type.display_name
    except Exception:
        pass
    racks = find_drum_racks(track.devices)
    if racks:
        d["drum_pads"] = ["%s=%s" % (p["note_name"], p["name"]) for p in pad_list(racks[0][1])]
    return d


@command
def get_drum_pads(ctx, params):
    track = find_track(ctx, params.get("track"))
    racks = find_drum_racks(track.devices)
    if not racks:
        raise UserError("track %r has no Drum Rack" % track.name)
    return {"track": track_ref(ctx, track),
            "drum_racks": [{"device": d.name, "location": where, "pads": pad_list(d)}
                           for where, d in racks]}


# ---- song & transport

@command
def set_song(ctx, params):
    song = ctx.song
    notes = []
    if params.get("tempo") is not None:
        tempo = as_type(params["tempo"], float, "tempo")
        if not 20 <= tempo <= 999:
            raise UserError("tempo must be 20-999 BPM")
        song.tempo = tempo
    if params.get("time_signature") is not None:
        m = re.match(r"^\s*(\d+)\s*/\s*(\d+)\s*$", str(params["time_signature"]))
        if not m or int(m.group(2)) not in (1, 2, 4, 8, 16) or not 1 <= int(m.group(1)) <= 99:
            raise UserError("time_signature should look like '4/4', '3/4' or '7/8'")
        song.signature_numerator = int(m.group(1))
        song.signature_denominator = int(m.group(2))
    if params.get("root_note") is not None:
        song.root_note = pitch_class(params["root_note"])
    if params.get("scale") is not None:
        want = as_type(params["scale"], str, "scale")
        try:
            song.scale_name = want
        except Exception as e:
            raise UserError("Live rejected scale %r: %s" % (want, e))
        if str(song.scale_name).lower() != want.lower():
            notes.append("Live set the scale to %r" % song.scale_name)
    if params.get("scale_mode") is not None:
        song.scale_mode = as_type(params["scale_mode"], bool, "scale_mode")
    if params.get("loop") is not None:
        song.loop = as_type(params["loop"], bool, "loop")
    if params.get("loop_start") is not None:
        song.loop_start = max(0.0, as_type(params["loop_start"], float, "loop_start"))
    if params.get("loop_length") is not None:
        length = as_type(params["loop_length"], float, "loop_length")
        if length <= 0:
            raise UserError("loop_length must be more than 0")
        song.loop_length = length
    if params.get("metronome") is not None:
        song.metronome = as_type(params["metronome"], bool, "metronome")
    if params.get("launch_quantization") is not None:
        song.clip_trigger_quantization = quant_value(params["launch_quantization"])
    if params.get("swing") is not None:
        song.swing_amount = clamp(as_type(params["swing"], float, "swing"), 0.0, 1.0)
    if params.get("groove_amount") is not None:
        song.groove_amount = clamp(as_type(params["groove_amount"], float, "groove_amount"), 0.0, 1.31)
    if params.get("position") is not None:
        song.current_song_time = max(0.0, as_type(params["position"], float, "position"))
    d = {"tempo": num(song.tempo, 3),
         "time_signature": "%d/%d" % (song.signature_numerator, song.signature_denominator),
         "key": key_info(song),
         "loop": {"on": song.loop, "start": num(song.loop_start), "length": num(song.loop_length)},
         "metronome": song.metronome,
         "launch_quantization": quant_name(song.clip_trigger_quantization)}
    if notes:
        d["notes"] = notes
    return d


@command
def transport(ctx, params):
    song = ctx.song
    action = need(params, "action", str).strip().lower().replace("-", "_").replace(" ", "_")
    if action == "play":
        start = params.get("from_beat", params.get("from"))
        if start is not None:
            # continue_playing() resumes from where playback last stopped, ignoring a position
            # set while stopped, so start first and then jump.
            pos = max(0.0, as_type(start, float, "from_beat"))
            if not song.is_playing:
                song.current_song_time = pos
                song.start_playing()
            song.current_song_time = pos
        else:
            song.start_playing()
    elif action == "continue":
        song.continue_playing()
    elif action == "stop":
        song.stop_playing()
    elif action == "stop_all_clips":
        song.stop_all_clips()
    elif action in ("record", "record_on"):
        song.record_mode = True
    elif action == "record_off":
        song.record_mode = False
    elif action == "session_record_on":
        song.session_record = True
    elif action == "session_record_off":
        song.session_record = False
    elif action in ("back_to_arrangement", "back_to_arranger"):
        song.back_to_arranger = False
    elif action == "tap_tempo":
        song.tap_tempo()
    else:
        raise UserError("action should be play, continue, stop, stop_all_clips, record_on, "
                        "record_off, session_record_on, session_record_off, back_to_arrangement "
                        "or tap_tempo")
    return {"action": action, "is_playing": song.is_playing,
            "position_beats": num(song.current_song_time, 3)}


@command
def undo(ctx, params):
    song = ctx.song
    done = 0
    for _ in range(max(1, opt(params, "steps", 1, int))):
        if not song.can_undo:
            break
        song.undo()
        done += 1
    return {"undone": done}


@command
def redo(ctx, params):
    song = ctx.song
    done = 0
    for _ in range(max(1, opt(params, "steps", 1, int))):
        if not song.can_redo:
            break
        song.redo()
        done += 1
    return {"redone": done}


# ---- tracks

@command
def create_track(ctx, params):
    song = ctx.song
    kind = opt(params, "kind", "midi", str).strip().lower()
    index = opt(params, "index", -1, int)
    if kind == "return":
        song.create_return_track()
        track = list(song.return_tracks)[-1]
    elif kind in ("midi", "audio"):
        if index < -1 or index > len(song.tracks):
            index = -1
        if kind == "midi":
            song.create_midi_track(index)
        else:
            song.create_audio_track(index)
        tracks = list(song.tracks)
        track = tracks[-1] if index == -1 else tracks[index]
    else:
        raise UserError("kind should be 'midi', 'audio' or 'return'")
    if params.get("name") is not None:
        track.name = str(params["name"])
    if params.get("color") is not None:
        track.color = parse_color(params["color"])
    return track_summary(ctx, track, None, False)


@command
def delete_track(ctx, params):
    song = ctx.song
    track = find_track(ctx, params.get("track"))
    ref, name = track_ref(ctx, track), track.name
    if ref == "master":
        raise UserError("the master track can't be deleted")
    if isinstance(ref, int):
        if len(song.tracks) <= 1:
            raise UserError("Live needs at least one track")
        song.delete_track(ref)
    else:
        for i, t in enumerate(song.return_tracks):
            if t == track:
                song.delete_return_track(i)
                break
    return {"deleted": name, "was": ref}


@command
def duplicate_track(ctx, params):
    track = find_track(ctx, params.get("track"))
    ref = track_ref(ctx, track)
    if not isinstance(ref, int):
        raise UserError("only regular tracks can be duplicated")
    ctx.song.duplicate_track(ref)
    new = list(ctx.song.tracks)[ref + 1]
    if params.get("name") is not None:
        new.name = str(params["name"])
    return track_summary(ctx, new, ref + 1, False)


@command
def set_track(ctx, params):
    track = find_track(ctx, params.get("track"))
    kind = track_kind(ctx, track)
    md = track.mixer_device
    if params.get("name") is not None:
        track.name = str(params["name"])
    if params.get("color") is not None:
        track.color = parse_color(params["color"])
    for attr in ("mute", "solo"):
        if params.get(attr) is not None:
            if kind == "master":
                raise UserError("the master track has no %s" % attr)
            setattr(track, attr, as_type(params[attr], bool, attr))
    if params.get("arm") is not None:
        if not getattr(track, "can_be_armed", False):
            raise UserError("track %r can't be armed" % track.name)
        track.arm = as_type(params["arm"], bool, "arm")
    if params.get("volume_db") is not None:
        apply_param_change(md.volume, {"display_value": params["volume_db"]})
    if params.get("volume") is not None:
        apply_param_change(md.volume, {"value": params["volume"]})
    if params.get("pan") is not None:
        apply_param_change(md.panning, {"value": clamp(as_type(params["pan"], float, "pan"), -1.0, 1.0)})
    sends = params.get("sends")
    if sends is not None:
        if not isinstance(sends, dict):
            raise UserError("sends should be an object like {\"A\": -12} (dB per return)")
        all_sends = list(md.sends)
        for k, v in sends.items():
            s = str(k).strip().upper()
            i = LETTERS.index(s) if len(s) == 1 and s in LETTERS else as_type(k, int, "sends key")
            if not 0 <= i < len(all_sends):
                raise UserError("send %s doesn't exist" % k)
            apply_param_change(all_sends[i], {"display_value": v})
    if params.get("monitoring") is not None:
        m = str(params["monitoring"]).strip().lower()
        if m not in MONITORING:
            raise UserError("monitoring should be in, auto or off")
        track.current_monitoring_state = MONITORING.index(m)
    if params.get("fold") is not None:
        if kind != "group":
            raise UserError("only group tracks can be folded")
        track.fold_state = as_type(params["fold"], bool, "fold")
    return track_summary(ctx, track, None, False)


# ---- scenes

@command
def create_scene(ctx, params):
    song = ctx.song
    index = opt(params, "index", -1, int)
    if index < -1 or index > len(song.scenes):
        index = -1
    scene = song.create_scene(index)
    scenes = list(song.scenes)
    i = len(scenes) - 1 if index == -1 else index
    scene = scenes[i]
    if params.get("name") is not None:
        scene.name = str(params["name"])
    if params.get("tempo") is not None:
        scene.tempo = as_type(params["tempo"], float, "tempo")
    return scene_info(scene, i)


@command
def set_scene(ctx, params):
    i, scene = find_scene(ctx, params.get("scene"))
    if params.get("name") is not None:
        scene.name = str(params["name"])
    if params.get("tempo") is not None:
        scene.tempo = as_type(params["tempo"], float, "tempo")
    if params.get("color") is not None:
        scene.color = parse_color(params["color"])
    return scene_info(scene, i)


@command
def fire_scene(ctx, params):
    i, scene = find_scene(ctx, params.get("scene"))
    scene.fire()
    return {"fired": i, "name": scene.name}


@command
def delete_scene(ctx, params):
    i, scene = find_scene(ctx, params.get("scene"))
    if len(ctx.song.scenes) <= 1:
        raise UserError("Live needs at least one scene")
    name = scene.name
    ctx.song.delete_scene(i)
    return {"deleted": i, "name": name}


# ---- clips

@command
def create_clip(ctx, params):
    track = find_track(ctx, params.get("track"))
    if track_kind(ctx, track) != "midi":
        raise UserError("create_clip makes MIDI clips, and track %r isn't a MIDI track" % track.name)
    length = opt(params, "length", 4.0, float)
    if length <= 0:
        raise UserError("length must be more than 0 beats")
    check_notes(params)
    i, slot = find_slot(ctx, track, need(params, "slot"), create_scenes=True)
    if slot.has_clip:
        if not opt(params, "overwrite", False, bool):
            raise UserError("track %r slot %d already has clip %r; pass overwrite=true or use "
                            "another slot" % (track.name, i, slot.clip.name))
        slot.delete_clip()
    slot.create_clip(length)
    clip = slot.clip
    if params.get("name") is not None:
        clip.name = str(params["name"])
    if params.get("color") is not None:
        clip.color = parse_color(params["color"])
    result = {"track": track_ref(ctx, track), "slot": i}
    if params.get("notes"):
        result["notes"] = write_notes(ctx, clip, params["notes"],
                                      extend=opt(params, "extend_clip", False, bool))
    result["clip"] = clip_info(clip)
    return result


@command
def create_arrangement_clip(ctx, params):
    track = find_track(ctx, params.get("track"))
    if track_kind(ctx, track) != "midi":
        raise UserError("track %r isn't a MIDI track" % track.name)
    if not hasattr(track, "create_midi_clip"):
        raise UserError("this Live version can't create Arrangement clips from scripts "
                        "(needs Track.create_midi_clip)")
    start = need(params, "start", float)
    length = need(params, "length", float)
    if start < 0 or length <= 0:
        raise UserError("start must be 0 or more and length more than 0")
    check_notes(params)
    clip = track.create_midi_clip(start, length)
    if clip is None:
        for c in arrangement_clips(track):
            if abs(c.start_time - start) < 1e-6:
                clip = c
                break
    if clip is None:
        raise UserError("Live didn't report the new clip")
    if params.get("name") is not None:
        clip.name = str(params["name"])
    if params.get("color") is not None:
        clip.color = parse_color(params["color"])
    result = {"track": track_ref(ctx, track)}
    if params.get("notes"):
        result["notes"] = write_notes(ctx, clip, params["notes"],
                                      extend=opt(params, "extend_clip", False, bool))
    clips = arrangement_clips(track)
    for i, c in enumerate(clips):
        if c == clip:
            result["arrangement_index"] = i
    result["clip"] = clip_info(clip, arrangement=True)
    return result


@command
def clip_to_arrangement(ctx, params):
    track, where, slot, clip = find_clip(ctx, params)
    if slot is None:
        raise UserError("give the Session clip to copy with 'slot'")
    if not hasattr(track, "duplicate_clip_to_arrangement"):
        raise UserError("this Live version can't copy clips to the Arrangement from scripts")
    start = need(params, "start", float)
    repeat = max(1, opt(params, "repeat", 1, int))
    step = opt(params, "every", None, float) or (clip.loop_end - clip.loop_start if clip.looping
                                                 else clip.length)
    for k in range(repeat):
        track.duplicate_clip_to_arrangement(clip, start + k * step)
    placed = [dict(arrangement_index=i, **clip_info(c, arrangement=True))
              for i, c in enumerate(arrangement_clips(track))
              if start - 1e-6 <= c.start_time < start + repeat * step - 1e-6]
    return {"track": track_ref(ctx, track), "copies": repeat, "every": num(step), "clips": placed}


@command
def create_audio_clip(ctx, params):
    track = find_track(ctx, params.get("track"))
    path = need(params, "file", str)
    if not os.path.isfile(path):
        raise UserError("file not found: %s" % path)
    if track_kind(ctx, track) != "audio":
        raise UserError("track %r isn't an audio track" % track.name)
    if params.get("slot") is not None:
        i, slot = find_slot(ctx, track, params["slot"], create_scenes=True)
        if slot.has_clip:
            raise UserError("slot %d already has a clip" % i)
        if not hasattr(slot, "create_audio_clip"):
            raise UserError("this Live version can't create Session audio clips from scripts")
        slot.create_audio_clip(path)
        return {"track": track_ref(ctx, track), "slot": i, "clip": clip_info(slot.clip, detail=True)}
    start = need(params, "start", float)
    if not hasattr(track, "create_audio_clip"):
        raise UserError("this Live version can't create Arrangement audio clips from scripts")
    track.create_audio_clip(path, start)
    for i, c in enumerate(arrangement_clips(track)):
        if abs(c.start_time - start) < 1e-6:
            return {"track": track_ref(ctx, track), "arrangement_index": i,
                    "clip": clip_info(c, arrangement=True, detail=True)}
    return {"track": track_ref(ctx, track), "created": True}


@command
def get_clip(ctx, params):
    track, where, slot, clip = find_clip(ctx, params)
    d = dict(where)
    d.update(clip_info(clip, arrangement=slot is None, detail=True))
    return d


@command
def set_clip(ctx, params):
    track, where, slot, clip = find_clip(ctx, params)
    if params.get("name") is not None:
        clip.name = str(params["name"])
    if params.get("color") is not None:
        clip.color = parse_color(params["color"])
    if params.get("looping") is not None:
        clip.looping = as_type(params["looping"], bool, "looping")
    if params.get("length") is not None:
        length = as_type(params["length"], float, "length")
        if length <= 0:
            raise UserError("length must be more than 0")
        _set_range(clip, "loop_start", "loop_end", None, clip.loop_start + length, "loop")
        _set_range(clip, "start_marker", "end_marker", None, clip.start_marker + length, "markers")
    _set_range(clip, "loop_start", "loop_end", opt(params, "loop_start", None, float),
               opt(params, "loop_end", None, float), "loop")
    _set_range(clip, "start_marker", "end_marker", opt(params, "start_marker", None, float),
               opt(params, "end_marker", None, float), "markers")
    if params.get("muted") is not None:
        clip.muted = as_type(params["muted"], bool, "muted")
    if params.get("launch_mode") is not None:
        m = str(params["launch_mode"]).strip().lower()
        if m not in LAUNCH_MODES:
            raise UserError("launch_mode should be one of %s" % ", ".join(LAUNCH_MODES))
        clip.launch_mode = LAUNCH_MODES.index(m)
    if params.get("legato") is not None:
        clip.legato = as_type(params["legato"], bool, "legato")
    if params.get("velocity_amount") is not None:
        clip.velocity_amount = clamp(as_type(params["velocity_amount"], float, "velocity_amount"), 0.0, 1.0)
    if params.get("pitch_coarse") is not None:
        clip.pitch_coarse = as_type(params["pitch_coarse"], int, "pitch_coarse")
    if params.get("warping") is not None:
        clip.warping = as_type(params["warping"], bool, "warping")
    d = dict(where)
    d.update(clip_info(clip, arrangement=slot is None, detail=True))
    return d


def _set_range(obj, a, b, va, vb, label):
    if va is None and vb is None:
        return
    cur_a, cur_b = getattr(obj, a), getattr(obj, b)
    na = cur_a if va is None else va
    nb = cur_b if vb is None else vb
    if nb <= na:
        raise UserError("%s end (%s) must be after its start (%s)" % (label, num(nb), num(na)))
    if na >= cur_b:
        setattr(obj, b, nb)
        setattr(obj, a, na)
    else:
        setattr(obj, a, na)
        setattr(obj, b, nb)


@command
def delete_clip(ctx, params):
    track, where, slot, clip = find_clip(ctx, params)
    name = clip.name
    if slot is not None:
        slot.delete_clip()
    else:
        if not hasattr(track, "delete_clip"):
            raise UserError("this Live version can't delete Arrangement clips from scripts")
        track.delete_clip(clip)
    d = dict(where)
    d["deleted"] = name
    return d


@command
def duplicate_clip(ctx, params):
    track, where, slot, clip = find_clip(ctx, params)
    if slot is None:
        raise UserError("give the Session clip to copy with 'slot'")
    dest_track = find_track(ctx, params.get("to_track", params.get("track")))
    j, dest = find_slot(ctx, dest_track, need(params, "to_slot"), create_scenes=True)
    if dest.has_clip:
        if not opt(params, "overwrite", False, bool):
            raise UserError("target slot %d already has a clip; pass overwrite=true" % j)
        dest.delete_clip()
    slot.duplicate_clip_to(dest)
    return {"track": track_ref(ctx, dest_track), "slot": j, "clip": clip_info(dest.clip)}


@command
def fire_clip(ctx, params):
    track, where, slot, clip = find_clip(ctx, params)
    if slot is None:
        raise UserError("only Session clips can be launched")
    slot.fire()
    return where


@command
def stop_clip(ctx, params):
    track = find_track(ctx, params.get("track"))
    track.stop_all_clips()
    return {"track": track_ref(ctx, track), "stopped": True}


# ---- notes

@command
def add_notes(ctx, params):
    track, where, slot, clip = find_clip(ctx, params)
    result = dict(where)
    result.update(write_notes(ctx, clip, need(params, "notes", list),
                              replace=opt(params, "replace", False, bool),
                              extend=opt(params, "extend_clip", False, bool)))
    return result


@command
def get_notes(ctx, params):
    track, where, slot, clip = find_clip(ctx, params)
    if not clip.is_midi_clip:
        raise UserError("that's an audio clip")
    lo = parse_pitch(opt(params, "low_pitch", 0), "low_pitch")
    hi = parse_pitch(opt(params, "high_pitch", 127), "high_pitch")
    t0 = opt(params, "from_beat", -BIG, float)
    t1 = opt(params, "to_beat", BIG, float)
    notes = sorted((note_dict(n) for n in note_vector(clip, lo, hi, t0, t1)),
                   key=lambda d: (d["start"], d["pitch"]))
    d = dict(where)
    d["clip"] = clip_info(clip, arrangement=slot is None)
    d["count"] = len(notes)
    d["notes"] = notes
    return d


@command
def remove_notes(ctx, params):
    track, where, slot, clip = find_clip(ctx, params)
    if not clip.is_midi_clip:
        raise UserError("that's an audio clip")
    before = len(note_vector(clip))
    ids = params.get("ids")
    if ids is not None:
        ids = [as_type(x, int, "ids") for x in as_type(ids, list, "ids")]
        if hasattr(clip, "remove_notes_by_id"):
            clip.remove_notes_by_id(tuple(ids))
        else:
            raise UserError("this Live version can't remove notes by id")
    else:
        lo = parse_pitch(opt(params, "low_pitch", 0), "low_pitch")
        hi = parse_pitch(opt(params, "high_pitch", 127), "high_pitch")
        t0 = opt(params, "from_beat", -BIG, float)
        t1 = opt(params, "to_beat", BIG, float)
        clip.remove_notes_extended(lo, hi - lo + 1, t0, t1 - t0)
    after = len(note_vector(clip))
    d = dict(where)
    d.update({"removed": before - after, "notes_in_clip": after})
    return d


@command
def update_notes(ctx, params):
    track, where, slot, clip = find_clip(ctx, params)
    if not clip.is_midi_clip:
        raise UserError("that's an audio clip")
    changes = {}
    for i, ch in enumerate(need(params, "notes", list)):
        if not isinstance(ch, dict) or ch.get("id") is None:
            raise UserError("notes[%d] needs the note's 'id' (from get_notes)" % i)
        changes[as_type(ch["id"], int, "id")] = (i, ch)
    notes = note_vector(clip)
    found = set()
    for n in notes:
        hit = changes.get(n.note_id)
        if hit is None:
            continue
        i, ch = hit
        key = "notes[%d]" % i
        found.add(n.note_id)
        if ch.get("pitch") is not None:
            n.pitch = parse_pitch(ch["pitch"], key + ".pitch")
        if ch.get("start") is not None:
            n.start_time = as_type(ch["start"], float, key + ".start")
        if ch.get("duration") is not None:
            n.duration = max(1e-4, as_type(ch["duration"], float, key + ".duration"))
        if ch.get("velocity") is not None:
            n.velocity = clamp(as_type(ch["velocity"], float, key + ".velocity"), 1.0, 127.0)
        if ch.get("mute") is not None:
            n.mute = as_type(ch["mute"], bool, key + ".mute")
        if ch.get("probability") is not None:
            n.probability = clamp(as_type(ch["probability"], float, key + ".probability"), 0.0, 1.0)
        if ch.get("velocity_deviation") is not None:
            n.velocity_deviation = clamp(as_type(ch["velocity_deviation"], float, key), -127.0, 127.0)
    clip.apply_note_modifications(notes)
    d = dict(where)
    d["updated"] = len(found)
    missing = sorted(set(changes) - found)
    if missing:
        d["missing_ids"] = missing
    return d


# ---- devices & browser

@command
def get_device(ctx, params):
    track, i, dev = resolve_device(ctx, params)
    flt = opt(params, "filter", None, str)
    limit = opt(params, "limit", 200, int)
    ps = []
    for j, p in enumerate(dev.parameters):
        if flt and flt.lower() not in p.name.lower():
            continue
        ps.append(param_info(p, j))
    d = device_info(dev, i)
    d["track"] = track_ref(ctx, track)
    d["parameter_count"] = len(dev.parameters)
    d["parameters"] = ps[:limit]
    if len(ps) > limit:
        d["parameters_truncated"] = True
    if getattr(dev, "can_have_drum_pads", False):
        d["pads"] = pad_list(dev)
    elif getattr(dev, "can_have_chains", False):
        d["chains"] = [{"index": k, "name": c.name, "devices": [x.name for x in c.devices]}
                       for k, c in enumerate(dev.chains)]
    try:
        presets = list(dev.presets)
        if presets:
            d["presets"] = presets[:100]
            d["selected_preset"] = dev.selected_preset_index
    except Exception:
        pass
    return d


@command
def set_device_parameters(ctx, params):
    track, i, dev = resolve_device(ctx, params)
    changes = need(params, "changes", list)
    out = []
    for k, ch in enumerate(changes):
        if not isinstance(ch, dict):
            raise UserError("changes[%d] should be an object like {parameter, value}" % k)
        j, p = find_param(dev, ch.get("parameter"))
        apply_param_change(p, ch)
        out.append(param_info(p, j))
    return {"track": track_ref(ctx, track), "device": dev.name, "parameters": out}


@command
def set_device(ctx, params):
    track, i, dev = resolve_device(ctx, params)
    if params.get("on") is not None:
        on = as_type(params["on"], bool, "on")
        p = list(dev.parameters)[0]
        p.value = p.max if on else p.min
    if params.get("name") is not None:
        dev.name = str(params["name"])
    if params.get("preset") is not None:
        dev.selected_preset_index = as_type(params["preset"], int, "preset")
    d = device_info(dev, i)
    d["track"] = track_ref(ctx, track)
    return d


@command
def delete_device(ctx, params):
    track = find_track(ctx, params.get("track"))
    i, dev = find_device_in(track.devices, need(params, "device"), "track %r" % track.name)
    name = dev.name
    track.delete_device(i)
    return {"track": track_ref(ctx, track), "deleted": name,
            "devices": [d.name for d in track.devices]}


@command
def insert_device(ctx, params):
    track = find_track(ctx, params.get("track"))
    name = need(params, "name", str)
    if not hasattr(track, "insert_device"):
        raise UserError("this Live version can't insert devices by name; use load_device")
    index = opt(params, "index", len(track.devices), int)
    try:
        track.insert_device(name, index)
    except Exception as e:
        raise UserError("Live couldn't insert %r: %s (only Live's own devices work here; "
                        "use load_device for presets and plug-ins)" % (name, e))
    return {"track": track_ref(ctx, track), "devices": [device_info(d, k) for k, d in enumerate(track.devices)]}


@command
def browser_list(ctx, params):
    path = opt(params, "path", "", str)
    if not path.strip():
        return {"categories": [name for name, _ in browser_roots(ctx)]}
    walked, item = resolve_browser_path(ctx, path)
    kids = list(item.children)
    offset = max(0, opt(params, "offset", 0, int))
    limit = opt(params, "limit", 200, int)
    out = []
    for ch in kids[offset:offset + limit]:
        ctx.remember(ch)
        out.append(browser_item_dict(ch, walked + "/" + ch.name))
    return {"path": walked, "count": len(kids), "offset": offset, "items": out}


@command
def browser_search(ctx, params):
    query = need(params, "query", str)
    words = [w for w in re.split(r"[\s/]+", query.lower()) if w]
    if not words:
        raise UserError("empty query")
    limit = clamp(opt(params, "limit", 20, int), 1, 200)
    found, meta = search_browser(ctx, words, _categories(params), limit,
                                 opt(params, "max_depth", 6, int),
                                 clamp(opt(params, "time_budget", 4.0, float), 0.5, 30.0),
                                 opt(params, "loadable_only", True, bool))
    d = {"query": query, "results": [browser_item_dict(item, path) for item, path in found]}
    d.update(meta)
    return d


@command
def load_device(ctx, params):
    track = find_track(ctx, params.get("track"))
    item, path = pick_browser_item(ctx, params)
    if not item.is_loadable:
        raise UserError("%r can't be loaded (it's a folder?)" % path)
    song = ctx.song
    song.view.selected_track = track
    devs = list(track.devices)
    if params.get("after_device") is not None:
        _, dev = find_device_in(devs, params["after_device"], "track %r" % track.name)
        song.view.select_device(dev)
    elif devs:
        song.view.select_device(devs[-1])
    if params.get("pad") is not None:
        racks = find_drum_racks(devs)
        if not racks:
            raise UserError("track %r has no Drum Rack" % track.name)
        drum = racks[0][1]
        note = parse_pitch(params["pad"], "pad")
        drum.view.selected_drum_pad = drum.drum_pads[note]
        song.view.select_device(drum)
    ctx.browser.load_item(item)
    return {"track": track_ref(ctx, track), "loaded": item.name, "path": path, "uri": item.uri,
            "devices": [device_info(d, k) for k, d in enumerate(track.devices)]}


# ---- automation, meters, view

def automation_param(ctx, track, params):
    target = params.get("target")
    if target is not None:
        t = str(target).strip().lower()
        md = track.mixer_device
        if t == "volume":
            return md.volume
        if t in ("pan", "panning"):
            return md.panning
        m = re.match(r"^send\s*[:#]?\s*([a-l]|\d+)$", t)
        if m:
            g = m.group(1)
            i = LETTERS.index(g.upper()) if g.isalpha() else int(g)
            sends = list(md.sends)
            if not 0 <= i < len(sends):
                raise UserError("send %s doesn't exist" % g.upper())
            return sends[i]
        raise UserError("target should be 'volume', 'pan' or 'send:A' (or give device + parameter)")
    _t, _i, dev = resolve_device(ctx, params)
    return find_param(dev, params.get("parameter"))[1]


@command
def set_envelope(ctx, params):
    track, where, slot, clip = find_clip(ctx, params)
    if slot is None:
        raise UserError("Live's API only writes envelopes into Session clips; Arrangement clips "
                        "and Arrangement automation lanes can't be written from scripts")
    p = automation_param(ctx, track, params)
    normalized = opt(params, "normalized", False, bool)
    shape = opt(params, "shape", "ramp", str).strip().lower()
    res = max(1.0 / 64, opt(params, "resolution", 0.0625, float))
    points = []
    for i, pt in enumerate(need(params, "points", list)):
        if isinstance(pt, dict):
            t, v = pt.get("time"), pt.get("value")
        elif isinstance(pt, (list, tuple)) and len(pt) == 2:
            t, v = pt
        else:
            raise UserError("points[%d] should be [time, value] or {time, value}" % i)
        t = as_type(t, float, "points[%d].time" % i)
        v = as_type(v, float, "points[%d].value" % i)
        if normalized:
            v = p.min + clamp(v, 0.0, 1.0) * (p.max - p.min)
        points.append((t, clamp(v, p.min, p.max)))
    if not points:
        raise UserError("points is empty")
    points.sort()
    if opt(params, "clear", True, bool):
        try:
            clip.clear_envelope(p)
        except Exception:
            pass
    env = clip.automation_envelope(p)
    if env is None:
        env = clip.create_automation_envelope(p)
    if env is None:
        raise UserError("Live can't automate %r in this clip" % p.name)
    steps = 0
    for (t0, v0), (t1, v1) in zip(points, points[1:]):
        span = t1 - t0
        if span <= 0:
            continue
        if shape == "step":
            env.insert_step(t0, span, v0)
            steps += 1
        else:
            n = max(1, int(math.ceil(span / res)))
            w = span / n
            for k in range(n):
                env.insert_step(t0 + k * w, w, v0 + (v1 - v0) * (float(k) / n))
                steps += 1
    t_last, v_last = points[-1]
    end = clip.loop_end if clip.looping else clip.end_marker
    env.insert_step(t_last, max(res, end - t_last), v_last)
    d = dict(where)
    d.update({"parameter": p.name, "points": len(points), "steps": steps + 1})
    return d


@command
def clear_envelope(ctx, params):
    track, where, slot, clip = find_clip(ctx, params)
    if params.get("target") is None and params.get("parameter") is None:
        clip.clear_all_envelopes()
        cleared = "all"
    else:
        p = automation_param(ctx, track, params)
        clip.clear_envelope(p)
        cleared = p.name
    d = dict(where)
    d["cleared"] = cleared
    return d


@command
def get_meters(ctx, params):
    song = ctx.song

    def meter(t):
        try:
            return {"left": num(t.output_meter_left, 3), "right": num(t.output_meter_right, 3)}
        except Exception:
            return None

    tracks = []
    for i, t in enumerate(song.tracks):
        if getattr(t, "has_audio_output", False):
            m = meter(t)
            if m:
                m.update({"track": i, "name": t.name})
                tracks.append(m)
    returns = []
    for i, t in enumerate(song.return_tracks):
        m = meter(t)
        if m:
            m.update({"track": "return:%s" % LETTERS[i], "name": t.name})
            returns.append(m)
    return {"is_playing": song.is_playing, "position_beats": num(song.current_song_time, 3),
            "tracks": tracks, "returns": returns, "master": meter(song.master_track)}


@command
def show(ctx, params):
    app, song = ctx.app, ctx.song
    view = params.get("view")
    if view is not None:
        name = VIEWS.get(str(view).strip().lower())
        if name is None:
            raise UserError("view should be one of: %s" % ", ".join(sorted(VIEWS)))
        app.view.show_view(name)
        app.view.focus_view(name)
    if params.get("track") is not None:
        track = find_track(ctx, params["track"])
        song.view.selected_track = track
        if params.get("slot") is not None:
            i, slot = find_slot(ctx, track, params["slot"])
            song.view.highlighted_clip_slot = slot
            if slot.has_clip:
                song.view.detail_clip = slot.clip
        if params.get("device") is not None:
            _, dev = find_device_in(track.devices, params["device"], "track %r" % track.name)
            song.view.select_device(dev)
    if params.get("scene") is not None:
        _, scene = find_scene(ctx, params["scene"])
        song.view.selected_scene = scene
    return {"ok": True}


# ---- debugging & batching

def resolve_object_path(ctx, path):
    parts = [p for p in re.split(r"[./]", path.strip()) if p]
    if not parts:
        raise UserError("empty path")
    head = parts[0].lower()
    roots = {"app": lambda: ctx.app, "song": lambda: ctx.song, "browser": lambda: ctx.browser,
             "live": lambda: Live}
    if head in roots:
        obj = roots[head]()
    elif head.startswith("track:"):
        obj = find_track(ctx, parts[0].split(":", 1)[1])
    elif head.startswith("return:") or head in ("master", "main"):
        obj = find_track(ctx, parts[0])
    else:
        raise UserError("path should start with app, song, browser, live, track:N, return:A or master")
    for part in parts[1:]:
        if re.match(r"^\d+$", part):
            try:
                obj = list(obj)[int(part)]
            except Exception:
                raise UserError("can't index %r with %s" % (type(obj).__name__, part))
        else:
            if not hasattr(obj, part):
                raise UserError("%s has no attribute %r" % (type(obj).__name__, part))
            obj = getattr(obj, part)
    return obj


@command
def inspect(ctx, params):
    path = opt(params, "path", "song", str)
    obj = resolve_object_path(ctx, path)
    members = sorted(n for n in dir(obj) if not n.startswith("_"))
    d = {"path": path, "type": type(obj).__name__, "members": members}
    if opt(params, "values", False, bool):
        values = {}
        for n in members:
            try:
                v = getattr(obj, n)
            except Exception:
                continue
            if v is None or isinstance(v, (bool, int, str)):
                values[n] = v
            elif isinstance(v, float):
                values[n] = num(v, 6)
            elif callable(v):
                continue
            else:
                try:
                    values[n] = "<%s, %d items>" % (type(v).__name__, len(v))
                except Exception:
                    values[n] = "<%s>" % type(v).__name__
        d["values"] = values
    return d


@command
def batch(ctx, params):
    """Run several commands in one round trip. Each still makes its own undo step(s)."""
    commands = need(params, "commands", list)
    stop = opt(params, "stop_on_error", True, bool)
    results = []
    for i, c in enumerate(commands):
        if not isinstance(c, dict):
            results.append({"ok": False, "error": "commands[%d] should be {cmd, params}" % i})
            if stop:
                break
            continue
        name = c.get("cmd")
        if name in ("batch", "reload"):
            results.append({"ok": False, "error": "%s can't run inside a batch" % name})
            if stop:
                break
            continue
        try:
            results.append({"ok": True, "result": dispatch(ctx, name, c.get("params") or {})})
        except UserError as e:
            results.append({"ok": False, "error": str(e)})
            if stop:
                break
        except Exception as e:
            results.append({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
            if stop:
                break
    return {"completed": sum(1 for r in results if r["ok"]), "total": len(commands),
            "results": results}
