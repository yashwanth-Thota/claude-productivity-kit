# readout — speak your terminal output with a sentiment-chosen voice

Read the last terminal output (or any text) **aloud**, picking voice + speed
from the text's sentiment. TTS is local and free (`say`); the tone detector is
Haiku 4.5 when an Anthropic key is present, a word-list heuristic otherwise.

## Install

```bash
readout --install   # prints a zsh hook — append it to ~/.zshrc
ln -s ~/local/readout/readout.py ~/local/bin/readout   # PATH
```

## Use

```bash
readout                       # speak the captured last output
readout "build passed"        # speak text
echo "killed pid 42" | readout# speak piped stdin
readout --auto on             # auto-speak after every command
readout --auto off            # […] off
readout --tone error "boom"   # force a tone
readout --dry-run "…"         # print tone/voice, don't speak
```

## Tones → voice (macOS `say`)

| tone | voice | rate | when |
|------|-------|------|------|
| neutral | Samantha | 175 | default / code / status |
| success | Moira | 190 | positive keywords |
| error | Daniel | 165 | failure keywords |
| calm | Karen | 150 | long blocks of text |

Tone wins from `--tone` > Haiku (if `ANTHROPIC_API_KEY` set) > local heuristic.
Haiku call ≈ 100 input tokens / 8 output — a few cents a month at personal idle.

## TTS backends

- `say` (default) — macOS built-in, local, free, zero deps.
- `edge` — `pip install edge-tts`; free neural voices, needs network.
- `piper` — local neural TTS; `pip install piper-tts`.

`--tts edge|piper` switches. Backend is chosen per invocation; env
`READOUT_TTS` could extend a default (not wired yet).

## "Last output" capture

The hook stores the previous command line in `~/.cache/readout/last_cmd.txt`
as a best-effort. For reliable output capture, pipe explicitly:
`expensive-thing | readout`. Auto mode reads the same source after each prompt
when the flag file is `1`.

## Notes / limits

- Whisper is speech→text, not text→speech. Reading aloud needs TTS; this tool
  uses `say`/`edge`/`piper`, not Whisper.
- Requires Python 3.9+. Type unions keep it 3.9-compatible (no `X | None`).
- Audio plays via the OS TTS engine — not tested in headless/CI shells.
