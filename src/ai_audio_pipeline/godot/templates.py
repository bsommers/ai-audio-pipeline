"""Godot 4 GDScript AudioManager and Agent Rules Markdown templates."""

from __future__ import annotations

from ai_audio_pipeline.errors import ValidationError
from ai_audio_pipeline.models import ExportAgentRulesRequest, ExportAgentRulesResult
from ai_audio_pipeline.paths import atomic_write_text, resolve_project_path

_AUDIO_MANAGER_GD = """\
extends Node

@onready var music_player: AudioStreamPlayer = AudioStreamPlayer.new()
var sync_stream: AudioStreamSynchronized
var _active_tween: Tween

func _ready() -> void:
\tmusic_player.bus = &"Music"
\tadd_child(music_player)

func load_stem_track(track_id: String, duration_fade: float = 1.0) -> void:
\tvar id_regex := RegEx.new()
\tid_regex.compile("^[a-z][a-z0-9_]{0,63}$")
\tif id_regex.search(track_id) == null:
\t\tpush_error("AudioManager: invalid track_id '%s'" % track_id)
\t\treturn
\tvar base_path := "res://assets/audio/stems/%s/%s" % [track_id, track_id]
\tvar melody_stream := load(base_path + "_melody.wav") as AudioStream
\tvar bass_stream := load(base_path + "_bass.wav") as AudioStream
\tvar drums_stream := load(base_path + "_drums.wav") as AudioStream
\tif melody_stream == null or bass_stream == null or drums_stream == null:
\t\tpush_error("AudioManager: failed to load stem track '%s' at %s" % [track_id, base_path])
\t\treturn

\tif _active_tween and _active_tween.is_valid():
\t\t_active_tween.kill()

\tsync_stream = AudioStreamSynchronized.new()
\tsync_stream.stream_count = 3

\tsync_stream.set_sync_stream(0, melody_stream)
\tsync_stream.set_sync_stream(1, bass_stream)
\tsync_stream.set_sync_stream(2, drums_stream)

\t# Start in Exploration state (melody audible, bass & drums muted)
\tsync_stream.set_sync_stream_volume(0, 0.0)
\tsync_stream.set_sync_stream_volume(1, -60.0)
\tsync_stream.set_sync_stream_volume(2, -60.0)

\tmusic_player.stream = sync_stream
\tif duration_fade > 0.0:
\t\tmusic_player.volume_db = -60.0
\t\tmusic_player.play()
\t\t_active_tween = create_tween()
\t\t_active_tween.tween_property(music_player, "volume_db", 0.0, duration_fade)
\telse:
\t\tmusic_player.volume_db = 0.0
\t\tmusic_player.play()

func set_combat_intensity(level: int, fade_time: float = 1.2) -> void:
\tif not sync_stream:
\t\treturn
\tvar clamped_level := clampi(level, 0, 2)
\t# level 0: Exploration (melody) | level 1: Tension (+bass) | level 2: Combat (+drums)
\tvar target_volumes := [
\t\t0.0,
\t\t0.0 if clamped_level >= 1 else -60.0,
\t\t0.0 if clamped_level >= 2 else -60.0,
\t]
\tif _active_tween and _active_tween.is_valid():
\t\t_active_tween.kill()
\tif fade_time <= 0.0:
\t\tfor i in range(3):
\t\t\tsync_stream.set_sync_stream_volume(i, target_volumes[i])
\t\treturn
\t_active_tween = create_tween().set_parallel(true)
\tfor i in range(3):
\t\tvar current_db := sync_stream.get_sync_stream_volume(i)
\t\t_active_tween.tween_method(
\t\t\tfunc(db: float) -> void: sync_stream.set_sync_stream_volume(i, db),
\t\t\tcurrent_db,
\t\t\ttarget_volumes[i],
\t\t\tfade_time
\t\t)
"""

_AGENT_RULES_MD = """\
# AI Game Audio Automation Specification (Godot 4 + Google Lyria)

## 1. Agent Role & Objective
You are the **Game Audio & Adaptive Music Engineer** for this Godot 4 project. Your job is to
generate, organize, stem-split, and wire adaptive audio assets into Godot scenes using the
`google-lyria` MCP server (`generate_music`, `stream_realtime_music`, `export_stem_set`,
`verify_stem_sync`, `crossfade_loop`, `configure_godot_import`, `ensure_music_bus`,
`wire_godot_project`, `export_agent_rules`).

---

## 2. Directory & Naming Conventions
Save all generated audio assets inside `res://assets/audio/` using strict `snake_case`:
* **Full Narrative / Cutscene Tracks:** `res://assets/audio/music/bgm_<scene>_full.wav`
* **30s Placeholder / Ambient Loops:** `res://assets/audio/music/loop_<zone>.mp3`
* **Interactive Stem Sets:** `res://assets/audio/stems/<track_id>/<track_id>_<layer>.wav`
  * Standard layer suffixes: `_drums.wav`, `_bass.wav`, `_melody.wav`, `_ambient.wav`
* **One-Shot Stingers:** `res://assets/audio/sfx/stinger_<name>.wav`

---

## 3. Model & Format Routing Rules
1. **Master Tracks & Concept Art Scoring (`generate_music`):**
   * Always use `model="lyria-3.5"` and `audio_format="wav"` (uncompressed 44.1 kHz 16-bit
     stereo PCM) so Godot's importer handles Ogg Vorbis/IMA ADPCM compression cleanly without
     double-encoding artifacts.
   * When level screenshots, sprites, or tilemaps exist in the project, pass them via
     `image_paths` (up to 10 images) to match the scene's visual palette and mood.
2. **Rapid 30s Loops (`generate_music`):**
   * Use `model="lyria-3-clip-preview"` (outputs `.mp3`) only for quick prototyping or ambient
     background beds.
3. **Interactive Stems & Adaptive State Generation (`export_stem_set` / `stream_realtime_music`):**
   * Uses `lyria-4` (`v1beta` Interactions API, 48 kHz 16-bit stereo `.wav`) when generating
     multi-layer interactive music stems or testing combat/exploration transitions. Set
     `play_live=False` during batch stem exports unless the user explicitly asks to audition live.
   * Note: `models/lyria-realtime-exp` was retired on 2026-12-15 and maps to `lyria-4`.

---

## 4. Automated Stem-Export Workflow
Use `export_stem_set` (or individual `stream_realtime_music` calls with identical `bpm` and
harmonic key/style prompts) to export isolated layers:

1. **Pass 1 — Percussion Stem (`<track_id>_drums.wav`):**
   * Call `stream_realtime_music` with `prompt="<genre/tempo> percussion and drum groove only,
     isolated drums"`, `mute_drums=False`, `mute_bass=True`, `bpm=<target_bpm>`.
2. **Pass 2 — Bass Stem (`<track_id>_bass.wav`):**
   * Call `stream_realtime_music` with `prompt="<genre/key> isolated bassline only, no melody,
     no drums"`, `mute_drums=True`, `mute_bass=False`, `bpm=<target_bpm>`.
3. **Pass 3 — Melodic / Harmonic Stem (`<track_id>_melody.wav`):**
   * Call `stream_realtime_music` with `prompt="<genre/key> lead melody and harmonic chords only,
     atmospheric"`, `mute_drums=True`, `mute_bass=True`, `bpm=<target_bpm>`.
4. **Sync Verification:** Ensure all three stems share the exact same `duration_seconds` and
   `bpm` so they align frame-accurately inside Godot's `AudioStreamSynchronized` resource.

---

## 5. Godot 4 Engine Integration Rules
When wiring generated audio into Godot 4 (`.tscn` or `.gd` scripts):

1. **Import Configuration (`.import` files):**
   * For looping BGM and stems (`bgm_*`, `loop_*`, `*_drums.wav`, `*_bass.wav`, `*_melody.wav`),
     ensure loop mode is enabled (`edit/loop_mode=1` for WAV forward loop, or `loop=true` for
     Ogg/MP3).
   * Keep one-shot stingers/fanfares set to `edit/loop_mode=0` (Disabled).
2. **Interactive Stem Playback (`AudioStreamSynchronized`):**
   * In Godot 4.3+, wire exported stems into an `AudioStreamPlayer` using an
     `AudioStreamSynchronized` stream (`stream_count = 3`).
   * Assign `_melody.wav` to Stream `0` (`0.0 dB`), `_bass.wav` to Stream `1` (`-60.0 dB`
     initial), and `_drums.wav` to Stream `2` (`-60.0 dB` initial).
   * Provide a GDScript helper (`AudioManager.gd`) using `create_tween()` to crossfade individual
     stream volumes (`set_sync_stream_volume(index, db)`) smoothly when game intensity changes
     (e.g., Exploration -> Alert -> Combat).
3. **Audio Bus Routing:**
   * Route all music and stem `AudioStreamPlayer` nodes to the `"Music"` bus (never `"Master"`),
     creating a `default_bus_layout.tres` entry if missing.
"""


def render_audio_manager_gd() -> str:
    """Return the Godot 4 AudioManager.gd GDScript template."""
    return _AUDIO_MANAGER_GD


def render_agent_rules_md() -> str:
    """Return the drop-in AGENTS.md / CLAUDE.md / .cursorrules specification."""
    return _AGENT_RULES_MD


def export_agent_rules(req: ExportAgentRulesRequest) -> ExportAgentRulesResult:
    """Write the Godot 4 audio automation rules file into project_root."""
    output_path = resolve_project_path(req.project_root, req.filename)
    if (output_path.exists() or output_path.is_symlink()) and not req.overwrite:
        raise ValidationError(
            f"Target rules file '{req.filename}' already exists and overwrite is False",
            field="overwrite",
            details={"output_path": str(output_path)},
        )
    atomic_write_text(output_path, render_agent_rules_md(), overwrite=req.overwrite)
    return ExportAgentRulesResult(output_path=output_path, written=True)
