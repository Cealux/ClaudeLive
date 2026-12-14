"""ClaudeLive: lets Claude drive Ableton Live through Live's own Python API.

Install: run install.py (copies this folder to <User Library>/Remote Scripts/ClaudeLive),
then pick "ClaudeLive" as a Control Surface in Live's Settings > Link, Tempo & MIDI.
"""
from .surface import ClaudeLive


def create_instance(c_instance):
    return ClaudeLive(c_instance)
