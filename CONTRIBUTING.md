# Contributing to Inkwisp

You can help without a GPU, a model download or access to anyone's voice.
The most useful first contributions are a reproducible Linux compatibility
report, a regression test for a misspelling, or a correction to the install
guide for your distribution.

## Find a place to start

| If you care about | Start here | Good first check |
| --- | --- | --- |
| Words, names and punctuation | [Dictionary](src/vocabulary.rs) | A rule must not change the middle of another word. |
| Models and languages | [Model manager](src/models.rs), [manifests](engine/models) | A corrupt file must not replace a working pack. |
| The app window | [GTK modules](desktop), [score tables](docs/model-scores.md) | Check narrow windows and keyboard navigation. |
| Keyboard and focus | [GNOME extension](dock/gnome-extension), [focus protocol](docs/focus.md) | A target change must never send a paste to the new window. |
| Other desktops | [Clipboard delivery](src/delivery.rs), [packaging](packaging) | Record the desktop, session type and package format you tried. |
| Download site | [Static site](site), [browser checks](qa/test_site.cjs) | Switch architectures and check the filename, command and download agree. |

## Run a local check

Fork the project on GitHub, clone your fork and create a branch. See the
[build prerequisites](docs/installation.md#build-from-source) for Rust,
PipeWire, libclang and GTK. These checks do not enable a service or install
anything in your profile.

```sh
git switch -c fix/my-change
cargo test --locked
cargo build --locked
gjs -m desktop/tests/ratings.mjs ./target/debug/inkwisp
gjs -m dock/tests/test_unit.mjs
gjs -m dock/tests/test_copilot.mjs
python3 -m unittest discover -s bench -p 'test_*.py'
```

For installer changes run `./packaging/test_isolated.sh --fixture`. For
desktop integration use the [isolated GNOME harness](qa/README.md).
Do not experiment on a live user's shortcuts, clipboard or model directory.
For a website-only change, serve it with
`python3 -m http.server 4188 --bind 127.0.0.1 --directory site`. With
Playwright and Chromium available, `node qa/test_site.cjs` runs the
responsive and interaction checks. The published site needs no Node server.

## Send a change

1. Search [existing issues](https://github.com/AdarshJ173/inkwisp/issues).
   Discuss new workers, protocols or large dependency changes before building.
2. Make a small change, include the test that would have caught the bug, and
   update the nearest guide. Use public or synthetic fixtures, never private
   recordings, transcripts, key events, model weights or machine identifiers.
3. Open a pull request with the problem, what changed and the checks you
   actually ran. For a performance change, report the hardware, model,
   corpus, cold or warm state, median, p95 and errors. A fast wrong answer
   does not count. Do not start probes or benchmarks in the idle path.

The [architecture guide](docs/architecture.md) explains the boundaries.
Keep network use explicit, speech processing local, and workers replaceable.
Focus uncertainty must fall back to copying, not simulated keystrokes. Keep
reviews about the change and treat contributors with respect.

Contributions are accepted under the [MIT license](LICENSE). List external
code, datasets, models or art with their licenses in [THIRD_PARTY.md](THIRD_PARTY.md).
See [SECURITY.md](SECURITY.md) for sensitive reports.
