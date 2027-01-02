# Linux dictation: make one correction travel between models

Choosing the fastest decoder is not the same as choosing the fastest way to
write. For example, a recognizer might turn a project's name into two common
words. The user should be able to fix that phrase **once**, keep the correction
when switching engines, and replay the same utterance locally to see exactly
what changed. This is the product test for Inkwisp, not a claim of priority.

## What to borrow, and what not to compete on

| Project | Strong reference point | Decision for Inkwisp |
| --- | --- | --- |
| [Handy](https://github.com/cjpais/handy) | Local models, hold/toggle shortcuts and Wayland input options. | Make switching models an ordinary desktop operation, independent of Shell preferences. |
| [Voxtype](https://voxtype.io/docs/USER_MANUAL) | The strongest comparison here for Linux calibration: scores installed models for accuracy, speed and memory on the user's speech. | Do not claim model comparison as new. Show the raw and corrected result of the same audio, not a single opaque score. Avoid saving test recordings. |
| [Speech Note](https://flathub.org/en/apps/net.mkiol.SpeechNote) | Offline dictation, active-window insertion, reading and translation. | Focus on getting words into another app rather than building a document editor. |
| [OpenWhispr](https://docs.openwhispr.com/platform/linux) | Documents why hotkeys and clipboard tools differ across desktops. | Offer explicit compositor commands without asking users for access to every keyboard event. |
| [whisrs](https://github.com/y0sif/whisrs) | Broad Wayland and X11 coverage including input-method previews. | Provide a copy-only floor on other desktops. Do not claim focus-safe injection without a trusted bridge. |
| [Mochi](https://github.com/hatif03/mochi) | Local TinyASR packs, dictionary and optional formatting. | Small packs alone are not a differentiator. Do not require cloud rewriting or another language model. |

These are feature comparisons from project documentation, **not** a
head-to-head speed ranking. A reproducible comparison needs identical input,
hardware, power state, warm-up policy, language, output normalization and
timing boundaries. A GPU batch throughput number is not key-release latency.

## Evidence behind the design

- [Telegram's TinyASR model card](https://huggingface.co/TelegramMessenger/TinyASR)
  and [upstream implementation](https://github.com/dkaraush/tinyasr) describe
  compact INT4 packs, Silero voice detection and a full-context pass. The
  [Zipformer paper](https://arxiv.org/abs/2310.11230) describes attention reuse
  and lower-rate encoder stacks. Measure this implementation on the target
  CPU rather than extrapolating from phones or Apple silicon.
- [Cohere Transcribe 2 Nano](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano)
  has no free-form vocabulary prompt. Keep the correction layer after
  recognition and before delivery, so a switch of decoder doesn't silently
  turn it off. Corrections must be deliberate, whole-phrase and non-recursive.
- [LAHAJA](https://www.isca-archive.org/interspeech_2024/javed24_interspeech.html)
  reports accent and named-entity failures in Hindi. An English benchmark,
  even one including Indian English, does not establish accuracy in Hindi,
  Telugu, mixed-language conversations, or on a particular user's voice.
- [Hallucinations in Neural ASR](https://arxiv.org/abs/2401.01572) warns
  that word error rate alone can hide hallucinations. [Calm-Whisper](https://arxiv.org/abs/2505.12969)
  studies non-speech hallucinations specifically in Whisper, not these two
  engines. Track false outputs separately from speech WER, and do not treat
  passing three quiet clips as proof of immunity to music or background TV.

## Acceptance criteria

1. Opening Inkwisp shows a real window. Closing it leaves the daemon available
   and never starts a recording. Model downloads require an explicit action.
2. Local tests do not paste, change the active model, retain recordings or
   create a transcript history. Only explicitly saved replacements persist.
3. Check both the usual latency and the slow tail, plus recognition errors,
   silence and memory. Separate file-to-text from microphone-to-paste tests.
   Report regressions and hardware limits, not a universal winner.
