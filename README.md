# ClaudeLive

Lets Claude control Ableton Live (12.2 or later, including the Live 13 beta): create tracks and
clips, write notes, load instruments and effects, set parameters, automate, mix and play.

```
Claude ──MCP (stdio)──> mcp_server.py ──JSON lines, TCP 127.0.0.1:9361──> ClaudeLive Remote Script (inside Live)
```

| File | What it is |
|---|---|
| `remote_script/ClaudeLive/` | The MIDI Remote Script that runs inside Live. `surface.py` holds the socket server and the queue that runs commands on Live's main thread; `handlers.py` holds the commands. |
| `install.py` | Copies the Remote Script into your User Library. |
| `live_client.py` | Python client for the socket protocol. |
| `livecli.py` | Command-line client, handy for testing: `python livecli.py get_song`. |
| `mcp_server.py` | The MCP server: 45 tools for Claude. |
| `requirements.txt` | Packages for the MCP server's virtual environment. |

## Setup

1. Install the Remote Script: `python install.py` (copies it to `<User Library>\Remote Scripts\ClaudeLive`).
2. Restart Live. In **Settings > Tempo & MIDI** (Live 12: **Link, Tempo & MIDI**), set a free
   **Control Surface** slot to **ClaudeLive**, with Input and Output left at None.
3. Check the connection: `python livecli.py ping`.
4. Create the MCP server's environment:
   `python -m venv .venv`, then `.venv\Scripts\python -m pip install -r requirements.txt`.
5. Register the server with Claude Code (user scope, so every project gets it):
   ```
   claude mcp add ableton --scope user -- "<this folder>\.venv\Scripts\python.exe" "<this folder>\mcp_server.py"
   ```
   New sessions then have the tools as `mcp__ableton__*`. For the chat side of the Claude desktop
   app, add the same command and argument under `mcpServers` in `claude_desktop_config.json`.
6. Optional, OpenAI Codex (app, CLI and IDE extension share `%USERPROFILE%\.codex\config.toml`):
   ```
   codex mcp add ableton -- "<this folder>\.venv\Scripts\python.exe" "<this folder>\mcp_server.py"
   ```
   The Windows app doesn't put `codex` on PATH; its own copy is `app\resources\codex.exe` inside
   the app's folder under `C:\Program Files\WindowsApps\OpenAI.Codex_*`. Then add
   `tool_timeout_sec = 120` (and `startup_timeout_sec = 30`) under `[mcp_servers.ableton]` in
   `config.toml`: loading a large preset can take longer than Codex's 60 s default. Restart Codex.
7. Optional, Google Antigravity: add the server to its global MCP file,
   `%USERPROFILE%\.gemini\config\mcp_config.json` (older builds read
   `.gemini\antigravity\mcp_config.json`):
   ```json
   {
     "mcpServers": {
       "ableton": {
         "command": "<this folder>\\.venv\\Scripts\\python.exe",
         "args": ["<this folder>\\mcp_server.py"]
       }
     }
   }
   ```
   Restart Antigravity. When it connects it caches each tool's schema in
   `.gemini\antigravity\mcp\ableton\`, which is a quick way to check it worked.

Several clients can be connected at the same time; Live runs their commands one at a time, so
just don't let two agents edit the same set at once.

## Conventions

- Times and lengths are in beats (quarter notes); a 4/4 bar is 4 beats.
- Pitches are MIDI numbers or names, and Live calls 60 "C3" (so C1 = 36, the usual kick pad).
- Tracks: index from 0, a name or unique part of one, `return:A`, or `master`.
- Clips: `track` + `slot` for Session clips; `track` + `arrangement_index` or `at` (a beat) for
  Arrangement clips. Note starts are relative to the clip.

## The tools

- **Song:** `get_song`, `set_song` (tempo, meter, key and scale, loop, quantization), `transport`, `undo`, `redo`
- **Tracks and scenes:** `create_track`, `set_track` (mixer, sends, arm), `duplicate_track`, `delete_track`, `create_scene`, `set_scene`, `fire_scene`, `delete_scene`
- **Clips:** `create_clip`, `create_arrangement_clip`, `clip_to_arrangement`, `create_audio_clip`, `get_clip`, `set_clip`, `duplicate_clip`, `delete_clip`, `fire_clip`, `stop_clip`
- **Notes:** `add_notes`, `get_notes`, `update_notes`, `remove_notes`, `transform_notes` (transpose, quantize, humanize, stretch, velocity), `add_step_pattern` (step-sequencer strings such as `"x---x---x---x---"`, with drum pad names, accents, ghosts and swing)
- **Devices and browser:** `browser_search`, `browser_list`, `load_device`, `insert_device` (Live's built-in devices by name), `get_device`, `set_device_parameters` (by raw value, 0-1, or display text such as `"800 Hz"`), `set_device`, `delete_device`, `get_drum_pads`
- **Automation, meters, view:** `set_envelope`, `clear_envelope`, `get_meters`, `show`
- **Advanced:** `run_batch` (several commands in one round trip), `inspect` (read-only look at Live's object model)

`add_notes` and the clip-creating tools check how many notes Live actually kept, and warn about
notes that fall outside the clip's loop, so silent problems get reported.

## Command line

```
python livecli.py get_song
python livecli.py create_track kind=midi name=Lead
python livecli.py insert_device track=Lead name=Drift
python livecli.py create_clip track=Lead slot=0 length=8
python livecli.py --file steps.json          # a {"cmd", "params"} object, or a list that runs as a batch
python livecli.py --timeout 60 browser_search query=piano
```

`key=value` values are read as JSON when they parse (numbers, true/false, lists), and as text
otherwise. Windows PowerShell 5.1 drops the double quotes inside arguments, so put anything with
JSON in it (such as notes) in a file and use `--file`, e.g. `steps.json` containing
`{"cmd": "add_notes", "params": {"track": "Lead", "slot": 0, "notes": [{"pitch": "A3", "start": 0, "duration": 1}]}}`. The CLI uses the bridge's command names, which match the MCP tool names; the MCP-only
helpers (`add_step_pattern`, `transform_notes`, peak-polling in `get_meters`) aren't available there.

## Security

- The Remote Script listens on 127.0.0.1 only. Every request must carry the token in `.token`, a
  random value created on first start inside the installed Remote Script folder.
- No command runs code. `inspect` only reads attributes.
- Commands run one at a time on Live's main thread. If a modal dialog is open in Live, requests
  wait and then time out.

## Changing the Remote Script

- After editing `handlers.py`: `python install.py`, then `python livecli.py reload`. No restart needed.
- After editing `surface.py` or `__init__.py`: `python install.py`, then restart Live (or set the
  Control Surface to None and back to ClaudeLive).
- Live's log is `%APPDATA%\Ableton\Live <version>\Preferences\Log.txt`; search it for "ClaudeLive".

## Limits

- Live's scripting API can't export or bounce audio, record from audio inputs on its own, or edit
  samples and warp markers.
- Plug-in parameters are reachable only if Live exposes them (configure them in the plug-in's
  device view).
- `browser_search` walks the browser tree, so a huge library can need a larger `time_budget`.
- One tool call can make several undo steps; `undo` reverts them one at a time.
- Loading into a single Drum Rack pad (`load_device` with `pad`) is experimental.

## Uninstall

1. `claude mcp remove ableton -s user`; `codex mcp remove ableton` if you added it to Codex; for
   Antigravity, delete the `ableton` entry from `.gemini\config\mcp_config.json`.
2. In Live, set the Control Surface back to None, then delete `<User Library>\Remote Scripts\ClaudeLive`.

## License

MIT, see [LICENSE](LICENSE).
