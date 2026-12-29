# GNOME Wayland Focus & Editable-Target Classification

Inkwisp uses a private, fail-closed focus classifier in `dock/gnome-extension/inkwisp-dock@inkwisp.app/focus.js` so every valid, unlocked, non-sensitive transcript is copied to the clipboard, while automatic paste (`Ctrl+V` or `Ctrl+Shift+V`) is dispatched only when live GNOME Shell compositor state confirms the original editable control still has focus.

## Signal Model & Privacy Boundaries

- **Compositor-native signals only**: Reads GNOME Shell 51 in-process state from `Main.inputMethod.currentFocus` (`zwp_text_input_v3` `Clutter.InputFocus`), `Clutter.InputContentPurpose` / `Clutter.InputContentHintFlags`, `IBusManager` (`focus-in`, `focus-out`, `set-content-type`, `ready(false)`), `global.display.focus_window`, `Main.screenShield`, `Main.sessionMode`, `Main.overview`, `Main.modalCount`, and Shell modal actors (`St.PasswordEntry` / `Clutter.Text.password_char`).
- **Zero extra permissions or settings changes**: Requires no `sudo`, no `/dev/uinput` or `/dev/input`, no AT-SPI tree enumeration, no public D-Bus paste endpoint, and no `toolkit-accessibility` or other `gsettings` mutations. All live headless qualification checks run with `org.gnome.desktop.interface toolkit-accessibility=false`.
- **Zero content access**: Never reads editable field contents, surrounding text, widget labels/names, or window titles. Window identity uses only compositor IDs (`window_id`, `wm_class`, `app_id`, `pid`) and an opaque control fingerprint `target_key = w:<win>|f:<focusObjId>|g:<focusGeneration>|s:<signalSource>|p:<purpose>|t:<isTerminal>`.
- **Fail-closed delivery rules**:
  - **Screen lock or sensitive/password focus** (`PASSWORD`, `PIN`, `HIDDEN_TEXT`, `SENSITIVE_DATA`, `PRIVATE`, Shell `St.PasswordEntry`, `gcr-prompter`, `pinentry*`, `*polkit*`, `*askpass*`, KeePassXC, 1Password, Bitwarden): Hard cancel (`allowClipboard: false, allowPaste: false, pasteChord: 'none'`).
  - **Confirmed editable control with matching `(window_id, target_key)`**: Clipboard write plus `Ctrl+V` for GUI controls or `Ctrl+Shift+V` for confirmed terminal viewports.
  - **Terminal GUI child control refinement**: Inside an allowlisted terminal app (such as `org.gnome.Ptyxis`), `Vte.Terminal` (`CLUTTER_PURPOSE.TERMINAL=12`) and plain `NORMAL/NONE` terminal surfaces preserve `Ctrl+Shift+V`, while GUI child controls reporting an explicit non-terminal input purpose (`ALPHA`, `DIGITS`, `NUMBER`, `PHONE`, `URL`, `EMAIL`, `NAME`, `DATE`, `TIME`, `DATETIME`) or GUI text-editing hints (`COMPLETION`, `SPELLCHECK`, `AUTO_CAPITALIZATION` / IBus equivalents) select `Ctrl+V`. Switching between the terminal pane and a child entry inside the same window invalidates `target_key` and fails closed to copy-only.
  - **Missing, non-editable, ambiguous, modal/Overview, or changed target** (including same-window control switches or editable-to-read-only transitions): Copy-only (`allowClipboard: true, allowPaste: false, pasteChord: 'none'`).
- **Defense in depth**: Both the Rust state machine (`src/state.rs`) and the GNOME extension pre-dispatch check (`bridge.js` calling `focus.js:verifyDeliveryTarget(...)`) validate editable confirmation and `target_key` right before virtual paste emission, allowing the extension to downgrade an incoming `paste` intent to copy-only with an accurate ACK even inside an unchanged window.

## Separation from Physical Shortcuts

Focus classification is strictly decoupled from physical hotkey handling and synthetic key dispatch:

1. **Trigger capture (`copilot.js`, `copilot-state.js`, `extension.js`)**: Owns GNOME Shell Mutter accelerator registration for the physical Copilot key and `<Super><Alt>v` fallback. `focus.js` never registers keybindings, never intercepts or observes user typing, and never reads input devices.
2. **Focus verification (`focus.js`)**: Purely passive state inspection and change notifications (`captureFocusSnapshot`, `watchFocusChanges`, `verifyDeliveryTarget`). Emits zero synthetic input events.
3. **Delivery dispatch (`bridge.js`)**: Writes to `St.Clipboard` and emits a single virtual `Ctrl+V` or `Ctrl+Shift+V` chord via `Clutter.Seat.create_virtual_device` only after `verifyDeliveryTarget(...)` approves and after held physical modifiers clear (bounded modifier-release wait), never sending `Enter` or arbitrary typed characters.
4. **Test boundary**: Automated checks in `dock/tests/test_focus.js` and `dock/tests/test_focus_gnome_headless.py` validate compositor focus classification inside isolated headless GNOME Shell 51 with `toolkit-accessibility=false`; physical keyboard debounce and live desktop ergonomics remain separate manual hardware checks tracked in [docs/verification.md](verification.md).

## Tested Userspace Stack

Verified on Arch/CachyOS Wayland with `org.gnome.desktop.interface toolkit-accessibility=false`:

| Component | Package Version |
| --- | --- |
| GNOME Shell | `gnome-shell 1:51.2-1.1` |
| Mutter | `mutter 51.2-2` |
| GJS | `gjs 2:1.90.2-1.1` |
| GTK4 | `gtk4 1:4.24.2-1.1` |
| VTE4 | `vte4 0.84.3-1.1` |
| IBus | `ibus 1.5.35-1.1` |
| Ptyxis | `ptyxis 50.1-1.3` |

## Verification Commands & Real Pass Matrix

Run both suites locally (fully isolated; zero live host session or dconf mutations):

```bash
gjs -m dock/tests/test_focus.js
python3 dock/tests/test_focus_gnome_headless.py
```

### Live Isolated Headless GNOME Shell 51 Suite (`11/11 PASS`)

Executed via `python3 dock/tests/test_focus_gnome_headless.py` using `qa/harness/isolated_env.py` (`enable_gnome_shell=True`, `enable_pipewire=False`, `enable_atspi=False`, confirmed `toolkit-accessibility=false`):

| # | Scenario | Expected Verdict | Result |
| --- | --- | --- | --- |
| 1 | GTK4 editable `Gtk.TextView` + 1.2 s idle stability | Confirmed editable, `ctrl_v`, stable `target_key` | PASS |
| 1b | GNOME Shell Overview open over editable window | Copy-only (`no_focused_window`), never attributes background window | PASS |
| 2 | GTK4 non-editable `Gtk.Label` | Copy-only (`not_editable`), drift rejected | PASS |
| 3 | GTK4 terminal (`org.gnome.Ptyxis`) | Confirmed editable terminal, `ctrl_shift_v` | PASS |
| 4 | GTK4 `Gtk.PasswordEntry` | Hard cancel (`sensitive_focus`, zero clipboard, zero paste) | PASS |
| 5 | Same-window `Gtk.Entry` A -> `Gtk.Entry` B | Copy-only (`target_focus_changed`, `target_key` invalidated) | PASS |
| 6 | Same-window `Gtk.Entry` -> non-editable `Gtk.Button` | Copy-only (`not_editable`) even with unchanged `window_id` | PASS |
| 7 | GTK4 read-only `Gtk.TextView` (`set_editable(False)`) | Copy-only (`not_editable`) | PASS |
| 7b | Real GTK4 `Vte.Terminal` (neutral `app_id`) | Confirmed terminal via native `purpose=12`, `ctrl_shift_v` | PASS |
| 7c | `org.gnome.Ptyxis` `Vte.Terminal` -> GUI child `Gtk.Entry` (`URL` + `SPELLCHECK`) | Terminal pane `ctrl_shift_v`, GUI child `ctrl_v`, same-window switch -> copy-only (`target_focus_changed`) | PASS |
| 8 | Host `~/.config/dconf/user` integrity check | Zero host desktop mutations | PASS |

### Isolated GJS Unit Suite (`18/18 PASS`)

Executed via `gjs -m dock/tests/test_focus.js`:

| # | Unit Test | Result |
| --- | --- | --- |
| 1 | Standalone default snapshot fails closed with zero text/title fields | PASS |
| 2 | Confirmed Wayland editable GTK4/Firefox/Zed target allows `ctrl_v` | PASS |
| 3 | Confirmed Wayland terminal (Ptyxis / `purpose=TERMINAL` / Kitty / Alacritty) selects `ctrl_shift_v` | PASS |
| 4 | Terminal window without active IM focus fails closed as copy-only | PASS |
| 5 | Non-editable window (`Gtk.Label` / read-only view) fails closed as copy-only | PASS |
| 6 | Same-window editable -> read-only/no-target downgrade before dispatch (snapshot and `window_id`) | PASS |
| 7 | Same-window focus switch Entry A -> Entry B invalidates `target_key` (copy-only) | PASS |
| 8 | Same-window switch without IBus daemon detected via `cursor-location-changed` fallback | PASS |
| 9 | Window change mid-session downgrades to copy-only (`focus_changed`) | PASS |
| 10 | Password, Qt6 `HIDDEN_TEXT`, `SENSITIVE_DATA`, IBus `PIN`/`PRIVATE`, Shell `PasswordEntry`, sensitive apps hard-cancel | PASS |
| 11 | Screen lock (`screenShield` or `sessionMode`) hard-cancels zero clipboard & zero paste | PASS |
| 12 | Non-sensitive Shell modal / Overview does not attribute focus to background window | PASS |
| 13 | XWayland IBus `focus-in` confirms editable, `ready(false)` resets stale state, window switch clears IBus | PASS |
| 14 | Chromium/Electron without active Wayland IME reports `ambiguous` and fails closed copy-only | PASS |
| 15 | `watchFocusChanges` notifies on transitions and cleans up all handlers on disconnect | PASS |
| 16 | Async IBus catch-up and no-op `set-content-type` do not spuriously invalidate `target_key` | PASS |
| 17 | Terminal app GUI child controls with explicit non-terminal purpose or hints select `ctrl_v` while preserving terminal `ctrl_shift_v` | PASS |
| 18 | Transient popup focus-steal (e.g. `wl-paste`) preserves password sensitivity during brief async `text-input-v3` re-enable gap | PASS |

## Safe Advice for Chromium, Chrome & Electron Apps on GNOME Wayland

Mutter implements version 2 of the Wayland `zwp_text_input_v3` protocol and does not implement `text-input-v1` ([Wayland Explorer `text-input-unstable-v3`](https://wayland.app/protocols/text-input-unstable-v3), [ArchWiki Fcitx5](https://wiki.archlinux.org/title/Fcitx5)). When a Chromium- or Electron-based app does not activate `zwp_text_input_v3` or IBus on GNOME Wayland, Inkwisp intentionally reports `editable_confidence: 'ambiguous'` and falls back to copy-only so it never sends blind `Ctrl+V` chords into non-editable panes.

Verified safe steps for users who want automatic paste in Chromium/Electron apps:

1. **Prefer current Chromium (M135+) and Electron (38+) on native Wayland**: Upstream Chromium enabled `WaylandTextInputV3` by default in M135 ([Chromium `ui/base/ui_base_features.cc`](https://chromium.googlesource.com/chromium/src/+/main/ui/base/ui_base_features.cc), [Chromium Issue 409589662](https://issues.chromium.org/issues/409589662)) and later removed the legacy `--enable-wayland-ime` / `--wayland-text-input-version` command-line switches from Ozone ([Chromium `ui/ozone/public/ozone_switches.cc`](https://chromium.googlesource.com/chromium/src/+/main/ui/ozone/public/ozone_switches.cc)). Current Electron automatically selects native Wayland when `XDG_SESSION_TYPE=wayland` and supports forcing it on the command line via `--ozone-platform=wayland` ([Electron Command Line Switches](https://github.com/electron/electron/blob/main/docs/api/command-line-switches.md)). Ensure no wrapper or config file is forcing `--ozone-platform=x11`.
2. **Older Chromium (M129-M134) or older Electron builds (< 38) only**: In those releases, `--enable-wayland-ime` alone defaulted to `text-input-v1` (unsupported on Mutter) unless paired with `--wayland-text-input-version=3` ([Chromium commit `5874fc33`](https://chromium.googlesource.com/chromium/src/+/5874fc33585ded8316f6a4336a25da64dc2a7027), [ArchWiki Chromium](https://wiki.archlinux.org/title/Chromium)). Pass per-app flags on launch or in a user `.desktop` copy:
   ```text
   --ozone-platform=wayland --enable-wayland-ime --wayland-text-input-version=3
   ```
   On Chromium M129-M134, `chrome://flags/#wayland-text-input-v3` can alternatively be set to `Enabled`.
3. **Avoid unsafe workarounds**: Do not pass `--no-sandbox`, do not enable global desktop `toolkit-accessibility` solely for dictation, and do not install `/dev/uinput` keystroke-injection daemons. If a legacy Electron app still omits `zwp_text_input_v3` and IBus, keep the safe copy-only fallback and press `Ctrl+V` manually.

## Known Limitations

- **Clients omitting both `zwp_text_input_v3` and IBus**: Legacy/custom Electron apps, XWayland apps without an active IBus context, or minimalist terminal emulators that do not engage either protocol fail closed to copy-only.
- **Ptyxis Find bar & plain `GtkSearchEntry` (`purpose=NORMAL, hints=0`)**: Neither `zwp_text_input_v3` nor `Clutter.InputContentPurpose` / `IBus.InputPurpose` defines a dedicated `SEARCH` purpose enum, and `ptyxis 50.1-1.3` (`ptyxis-find-bar.ui`, `ptyxis-window.ui`) uses plain `GtkEntry` / `GtkSearchEntry` controls reporting `purpose=0, hints=0` (indistinguishable on the compositor text-input protocol from non-VTE terminals that also report `purpose=0, hints=0`). Without AT-SPI widget inspection, plain `purpose=0, hints=0` child entries inside a terminal window remain `ctrl_shift_v`, while child controls with explicit non-terminal purposes (`URL`, `EMAIL`, `NUMBER`, `DIGITS`, `ALPHA`, `NAME`, `PHONE`, `DATE`, `TIME`, `DATETIME`) or GUI editing hints (`COMPLETION`, `SPELLCHECK`, `AUTO_CAPITALIZATION`) automatically switch to `ctrl_v`. Switching focus between a `Vte.Terminal` pane (`purpose=12`) and the Find bar (`purpose=0`) inside the same Ptyxis window always invalidates `target_key` and fails closed to copy-only.
- **Outside GNOME Shell**: When the GNOME extension is not connected, the daemon falls back strictly to unlocked `wl-copy` (copy-only) and never blind-pastes.
