# Inference engines — retired 2026-12-07

> **HISTORICAL — this channel no longer exists.** LunarShroud supports only **llama.cpp /
> llama-server**; there is no engine registry, remote engine, or per-conversation engine binding.

Until 2026-12-07 the app could point a conversation at registered OpenAI-compatible servers
(vLLM, SGLang, LM Studio, whisper.cpp, …) alongside locally spawned `llama-server` instances.
Keeping three half-built channels duplicated credential and failure paths, and the registered
engines were never installed or upgraded by the launcher. vLLM and SGLang do not run natively
on Windows, and the old `tts` purpose had no consumer.

## What to use instead

- **Run models:** process-managed `llama-server` builds and the integration-package picker.
- **Talk to models:** Chat bound to a running instance, or the local OpenAI-compatible gateway.
- **Speech:** only llama.cpp's native `/tts` synthesis on the bound build; external engines and
  STT are not offered. See [`LLAMA_CPP_INTEGRATION.md`](LLAMA_CPP_INTEGRATION.md).

The removal is pinned by `test_the_multi_engine_channel_is_gone_from_every_layer` and
`test_the_speech_config_keys_are_gone_from_the_config_and_the_client` (both directions:
the old entry points stay absent and the supported llama.cpp path stays wired).
