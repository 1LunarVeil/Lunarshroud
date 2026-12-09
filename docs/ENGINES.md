# Inference engines — retired 2026-12-07

> **This channel no longer exists.** LunarShroud supports **llama.cpp /
> llama-server** and nothing else. This page is kept for the record: it explains
> what was built, why it was removed, and what to do instead.

## What it was

Until 2026-12-07 the app had an engine registry: a JSON list of
OpenAI-compatible servers (`vLLM`, `SGLang`, LM Studio, `whisper.cpp`, …) that a
conversation could be pointed at instead of a locally spawned `llama-server`.
Each entry recorded `kind` (protocol), `launch` (who starts the process),
`purposes` (`chat` / `stt` / `tts`), a `base_url`, a model id, and the **name** of
an environment variable holding the API key.

It had: schema validation, loopback-by-default policy, a connect probe, capability
reporting, per-conversation binding, an estimated-token path for servers without
`/tokenize`, and its own test suite (`test_engines.py`, 45 cases plus a manual
end-to-end script against a fake OpenAI server).

## Why it was removed

*"也许是我的追求太多了，或许这个产品并不适合塞进来这么多东西…我决定了，将语音
功能与多引擎剔除，以后只做好 llama.cpp 的支持以及对 llm 的推理打磨。"*

The registry was well tested and still did not let the user *do* anything with a
non-llama.cpp model in the end. Every layer "looked done" — a form in Settings, a
route, a client, a documented protocol — while the thing a user actually needs
(pick a model, start it, talk to it, have it keep working) was spread thin across
three half-finished channels instead of deep on one.

Concretely, the cost of keeping it:

- Two protocols on one streaming path meant two failure vocabularies for the same
  button, and two sources of truth for "what API key is in play".
- `spawned` vs `remote` was a real distinction that users never benefited from,
  because the launcher never installed or upgraded engines — so `spawned` only
  ever meant llama.cpp anyway.
- vLLM and SGLang do not run natively on Windows; "just register it" assumed the
  user had already solved WSL, drivers and multi-GB downloads.
- The `tts` purpose had no consumer at all: registering a TTS server changed
  nothing, which is worse than not offering the option.

**"Supporting many engines" is not a capability, it is a promise split.** The same
engineering now goes into one path: port allocation, launch arguments, context
fitting, VRAM estimation, failure diagnosis.

## What replaced it

| Need | Where it lives now |
|---|---|
| Run a local model | Runtimes (register a `llama-server.exe` build) + Model Library |
| Talk to it | Chat, bound to a running instance |
| Agent tools over a project | The same instance; `POST /api/agent/runs` takes `instance_id` |
| Speech-to-text / text-to-speech | **Not provided.** See below |

## If you need an OpenAI-compatible server

Use it with a client that speaks that protocol directly. LunarShroud's own
management API is a *separate* concern: `docs/MANIFEST_AND_RUNTIME_MODEL.md` and
the local API server (`Settings → Local API service`) expose the launcher's own
`/v1/*` surface for other programs, which is unaffected by this removal.

## If you need voice

It is out of scope, deliberately, not "not yet". The previous design depended on
the user first running whisper.cpp / GPT-SoVITS and then wiring four settings
correctly; three attempts at making that pleasant produced three half-features
(none of which worked end to end without that external setup). Re-adding voice
means arguing against `AGENTS.md` §2.38 and §4, not adding a provider.

## Test coverage that pins the removal

`backend/tests/test_frontend_contracts.py`:

- `test_the_multi_engine_channel_is_gone_from_every_layer` — the modules, the
  routers and the client must all be absent, **and** llama.cpp must still be wired
  (so "deleted" cannot be confused with "the feature vanished by accident").
- `test_the_speech_config_keys_are_gone_from_the_config_and_the_client`.

Both assert in both directions on purpose: a suite that only checks "the entry
point is gone" cannot tell a deliberate removal from a regression that took the
whole capability with it.
