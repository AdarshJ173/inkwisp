# Building Linux releases

The [binary workflow](../../.github/workflows/binaries.yml) compiles Rust
and the CPU/Vulkan worker on native Ubuntu 24.04 x86-64 and ARM64 runners.
It does not upload a model, read a contributor's desktop settings or publish
a release. The first packages used [this run](https://github.com/AdarshJ173/inkwisp/actions/runs/53244874438).

## Prepare a build

1. Check out the intended revision with a clean tree and full Git history.
   Keep the version in `Cargo.toml`, AppStream metadata, release notes and
   website in sync. Check the [Linux tests](../../.github/workflows/check.yml).
2. Dispatch **Build release binaries** from Actions on that revision.
   Wait for all four jobs. Download the results with
   `gh run download RUN_ID -D target/release-download` into an empty directory.
   Treat artifacts as executable code. Only use a reviewed run from this
   repository, never an untrusted pull request.
3. Install Bash, Python 3, curl, Git, GNU tar, binutils, gettext, desktop-file-utils,
   librsvg, GLib tools, libarchive (`bsdtar`), AppStream and Flatpak. Run
   `./packaging/release/tools.sh`. It checks the pinned SHA-256 values of
   nFPM, appimagetool and the two target runtimes before they are used.
   If an upstream continuous build changes, review that release before
   updating its digest.

## Assemble packages

Run the following Bash script from the repository root. It can run on one
packaging host because each executable was compiled for its target already.
Use an empty output directory for each release.

```sh
./packaging/release/assemble.sh target/release-download dist
```

`package.sh` rejects mismatched component commits, changed binary inputs and
incorrect ELF architectures. It stages the native formats, a per-user archive
and an AppImage. The Flatpak then reuses the same executables and adds a
matched pair of clipboard utilities with corresponding Debian source,
patches and licenses. All temporary files go under `target/`.

## Verify before publishing

- Inspect `SHA256SUMS`, package metadata, the desktop entry and the extension
  schema. Verify `inkwisp --version`, `inkwisp models list` and the native
  worker's `info --json` on each target. Confirm there are no missing libraries.
- Install each format you can test in a disposable account or VM. Download
  a small pack, verify its checksum and use Voice check with a public fixture.
  Check fresh launch and removal without touching an existing desktop.
- For Flatpak use a **separate** test home and `FLATPAK_USER_DIR` or a VM.
  Verify that `flatpak run app.inkwisp.Inkwisp --version` and
  `flatpak run app.inkwisp.Inkwisp models list` work without granting home or
  host-spawn access. Desktop testing is separate from archive inspection.
- Create a draft release against the reviewed packaging commit. Upload the
  contents of the output directory, compare the published asset digests,
  then publish. Do not replace an existing public build silently.
- Update the URLs, byte sizes and commands in [the site](../../site/ink.js),
  [installation guide](../../docs/installation.md) and [README](../../README.md).
  Run [browser QA](../../qa/test_site.cjs). The [Pages workflow](../../.github/workflows/pages.yml)
  publishes only the static `site/` directory.
