# Readout

Speak the last terminal output (or given text) aloud, with a voice + speed
picked from the text's sentiment. TTS is local/free (`say`); tone comes from
Haiku 4.5 when `ANTHROPIC_API_KEY` is set, else a local word-list heuristic.

## Instructions

```bash
python3 ~/.claude/skills/readout/readout.py --auto status
```

Quote text when speaking arbitrary words, e.g.:

```bash
python3 ~/.claude/skills/readout/readout.py "build passed, all green"
printf '%s' "$anything" | python3 ~/.claude/skills/readout/readout.py
```

Piped stdin wins over args; with neither, speaks the captured last output
(`~/.cache/readout/last.txt`, maintained by a zsh hook from `readout --install`).

## Flags

- `--auto on|off|status` — toggle persisted auto-speak flag
- `--tone neutral|success|error|calm` — force a tone
- `--tts say|edge|piper` — TTS backend (default `say`)
- `--dry-run` — print tone/voice, don't speak

## Tones → voice

neutral → Samantha@175 · success → Moira@190 · error → Daniel@165 · calm → Karen@150

Best for short status strings; skip long output dumps (auto-mode may read a
command line, not full stdout — see the tool README for limits).
