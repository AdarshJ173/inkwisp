/**
 * Inkwisp Dock — Native GNOME Shell 51 Extension Preferences (Libadwaita / GTK4)
 *
 * Design principles:
 * - Strictly on-demand native preferences (never spawns background windows or services).
 * - Exposes ONLY settings genuinely honored live by org.gnome.shell.extensions.inkwisp-dock.
 * - Highlights the physical ASUS Copilot key as the primary control while offering a
 *   validated optional fallback shortcut capture dialog with clash protection.
 * - Compatible with GNOME Shell 48–51 (uses Adw.ShortcutLabel on Libadwaita >= 1.8 with
 *   graceful fallback to Gtk.ShortcutLabel on earlier Libadwaita).
 */

import Adw from 'gi://Adw?version=1';
import Gdk from 'gi://Gdk?version=4.0';
import Gio from 'gi://Gio';
import Gtk from 'gi://Gtk?version=4.0';

import {ExtensionPreferences} from 'resource:///org/gnome/Shell/Extensions/js/extensions/prefs.js';

export const SCHEMA_ID = 'org.gnome.shell.extensions.inkwisp-dock';
export const DEFAULT_SHORTCUT = '<Super><Alt>v';

const SUPPORTED_MOD_MASK =
    Gdk.ModifierType.CONTROL_MASK |
    Gdk.ModifierType.ALT_MASK |
    Gdk.ModifierType.SUPER_MASK |
    Gdk.ModifierType.SHIFT_MASK;

const PRIMARY_MOD_MASK =
    Gdk.ModifierType.CONTROL_MASK |
    Gdk.ModifierType.ALT_MASK |
    Gdk.ModifierType.SUPER_MASK;

const MODIFIER_KEYVALS = new Set([
    Gdk.KEY_Shift_L,
    Gdk.KEY_Shift_R,
    Gdk.KEY_Control_L,
    Gdk.KEY_Control_R,
    Gdk.KEY_Alt_L,
    Gdk.KEY_Alt_R,
    Gdk.KEY_Super_L,
    Gdk.KEY_Super_R,
    Gdk.KEY_Meta_L,
    Gdk.KEY_Meta_R,
    Gdk.KEY_Hyper_L,
    Gdk.KEY_Hyper_R,
    Gdk.KEY_ISO_Level3_Shift,
    Gdk.KEY_Caps_Lock,
    Gdk.KEY_Num_Lock,
    Gdk.KEY_Scroll_Lock,
]);

const CLIPBOARD_RESERVED = new Set([
    '<Control>v',
    '<Control><Shift>v',
    '<Control>c',
    '<Control><Shift>c',
    '<Control>x',
    '<Control>z',
    '<Control>a',
]);

const SYSTEM_RESERVED = new Set([
    '<Super>l',
    '<Super><Shift>l',
    '<Alt>Tab',
    '<Alt><Shift>Tab',
    '<Super>Tab',
    '<Super><Shift>Tab',
    '<Alt>F4',
    '<Control><Alt>Delete',
    '<Control><Alt>BackSpace',
]);

export const IDLE_VISIBILITY_OPTIONS = Object.freeze([
    {value: 'subtle', label: 'Subtle notch'},
    {value: 'hidden', label: 'Hidden until active'},
]);

export const MOTION_MODE_OPTIONS = Object.freeze([
    {value: 'system', label: 'Follow system'},
    {value: 'reduced', label: 'Reduced motion'},
    {value: 'full', label: 'Full motion'},
]);

export const MONITOR_MODE_OPTIONS = Object.freeze([
    {value: 'active', label: 'Active window monitor'},
    {value: 'primary', label: 'Primary monitor'},
]);

export const DELIVERY_MODE_OPTIONS = Object.freeze([
    {value: 'paste-and-copy', label: 'Copy & safe auto-paste'},
    {value: 'copy-only', label: 'Copy to clipboard only'},
]);

const ALL_SCHEMA_KEYS = Object.freeze([
    'copilot-key-enabled',
    'toggle-shortcut',
    'idle-visibility',
    'motion-mode',
    'monitor-mode',
    'delivery-mode',
    'socket-path',
]);

const MAX_UNIX_SUN_PATH_BYTES = 107;

/**
 * Format a keyval + modifier mask into a canonical GNOME accelerator string
 * (e.g., '<Super><Alt>v') matching GSettings conventions.
 *
 * @param {number} keyval
 * @param {number} mods
 * @returns {string}
 */
export function formatCanonicalAccelerator(keyval, mods) {
    const cleanMods = mods & SUPPORTED_MOD_MASK;
    const normalizedKeyval = _normalizeKeyval(keyval);
    const keyName = Gdk.keyval_name(normalizedKeyval);
    if (!keyName)
        return '';

    let prefix = '';
    if (cleanMods & Gdk.ModifierType.SUPER_MASK)
        prefix += '<Super>';
    if (cleanMods & Gdk.ModifierType.CONTROL_MASK)
        prefix += '<Control>';
    if (cleanMods & Gdk.ModifierType.ALT_MASK)
        prefix += '<Alt>';
    if (cleanMods & Gdk.ModifierType.SHIFT_MASK)
        prefix += '<Shift>';

    return `${prefix}${keyName}`;
}

/**
 * Canonicalize an existing accelerator string from GSettings for reliable comparisons.
 *
 * @param {string} accel
 * @returns {string}
 */
export function canonicalizeAcceleratorString(accel) {
    if (typeof accel !== 'string' || accel.trim().length === 0)
        return '';
    const [ok, keyval, mods] = Gtk.accelerator_parse(accel.trim());
    if (!ok || keyval === 0)
        return '';
    return formatCanonicalAccelerator(keyval, mods);
}

/**
 * Normalize keyvals produced by GTK4 key events so shifted letters and ISO_Left_Tab
 * produce clean, cross-layout GNOME Shell keybindings.
 *
 * @param {number} keyval
 * @returns {number}
 */
function _normalizeKeyval(keyval) {
    if (keyval === Gdk.KEY_ISO_Left_Tab)
        return Gdk.KEY_Tab;
    // Lowercase ASCII/Latin uppercase letters so <Shift>+V stores as <Shift>v
    const lower = Gdk.keyval_to_lower(keyval);
    if (lower !== keyval && lower >= 0x20 && lower <= 0x7e)
        return lower;
    return keyval;
}

/**
 * Validate a captured GTK4 key event for the optional alternative shortcut.
 * Pure function suitable for isolated headless unit testing.
 *
 * @param {number} keyval
 * @param {number} state
 * @returns {{status: 'ignore'|'cancel'|'clear'|'invalid'|'valid', accelerator?: string, displayLabel?: string, message?: string}}
 */
export function validateCapturedShortcut(keyval, state) {
    if (!keyval || MODIFIER_KEYVALS.has(keyval))
        return {status: 'ignore'};

    const mods = state & SUPPORTED_MOD_MASK;
    const normalizedKeyval = _normalizeKeyval(keyval);

    if (mods === 0 && normalizedKeyval === Gdk.KEY_Escape)
        return {status: 'cancel'};

    if (mods === 0 && normalizedKeyval === Gdk.KEY_BackSpace)
        return {status: 'clear'};

    // Explicitly protect the primary physical ASUS Copilot key (F23 / XF86Assistant) from clashes
    if (normalizedKeyval === Gdk.KEY_F23 || normalizedKeyval === Gdk.KEY_Assistant) {
        return {
            status: 'invalid',
            message: 'Reserved for the physical ASUS Copilot key. Choose a different combination.',
        };
    }

    // Require a primary modifier (Super, Ctrl, or Alt) so normal typing keys are never hijacked
    const hasPrimaryMod = (mods & PRIMARY_MOD_MASK) !== 0;
    const isDedicatedExtraFn =
        normalizedKeyval >= Gdk.KEY_F13 &&
        normalizedKeyval <= Gdk.KEY_F24 &&
        normalizedKeyval !== Gdk.KEY_F23;

    if (!hasPrimaryMod && !isDedicatedExtraFn) {
        return {
            status: 'invalid',
            message: 'Include at least one modifier such as Super, Ctrl, or Alt.',
        };
    }

    if (!Gtk.accelerator_valid(normalizedKeyval, mods)) {
        return {
            status: 'invalid',
            message: 'This key combination cannot be used as a GNOME shortcut.',
        };
    }

    const accelerator = formatCanonicalAccelerator(normalizedKeyval, mods);
    if (!accelerator) {
        return {
            status: 'invalid',
            message: 'Could not format this key combination.',
        };
    }

    const [parsedOk, parsedKeyval, parsedMods] = Gtk.accelerator_parse(accelerator);
    if (!parsedOk || parsedKeyval === 0) {
        return {
            status: 'invalid',
            message: 'This key combination is not recognized by GTK.',
        };
    }

    if (CLIPBOARD_RESERVED.has(accelerator)) {
        return {
            status: 'invalid',
            message: 'Conflicts with clipboard or terminal paste shortcuts. Use Super or Alt with another key.',
        };
    }

    if (SYSTEM_RESERVED.has(accelerator)) {
        return {
            status: 'invalid',
            message: 'Conflicts with a GNOME system shortcut. Choose another combination.',
        };
    }

    const displayLabel = Gtk.accelerator_get_label(parsedKeyval, parsedMods) || accelerator;
    return {
        status: 'valid',
        accelerator,
        displayLabel,
    };
}

/**
 * Validate the optional advanced Unix socket path override.
 * Empty string is valid and restores the default $XDG_RUNTIME_DIR/inkwisp/control.sock path.
 *
 * @param {string} raw
 * @returns {{valid: boolean, value: string, message?: string}}
 */
export function validateSocketPath(raw) {
    const trimmed = typeof raw === 'string' ? raw.trim() : '';
    if (trimmed.length === 0)
        return {valid: true, value: ''};

    if (!trimmed.startsWith('/')) {
        return {
            valid: false,
            value: trimmed,
            message: 'Socket override must be an absolute path starting with /.',
        };
    }

    if (/[\x00-\x1f\x7f]/.test(trimmed)) {
        return {
            valid: false,
            value: trimmed,
            message: 'Socket path cannot contain control or newline characters.',
        };
    }

    if (trimmed.endsWith('/')) {
        return {
            valid: false,
            value: trimmed,
            message: 'Socket path must point to a socket file, not a directory.',
        };
    }

    const byteLength = new TextEncoder().encode(trimmed).length;
    if (byteLength > MAX_UNIX_SUN_PATH_BYTES) {
        return {
            valid: false,
            value: trimmed,
            message: `Socket path exceeds the Linux ${MAX_UNIX_SUN_PATH_BYTES}-byte Unix socket limit.`,
        };
    }

    return {valid: true, value: trimmed};
}

/**
 * Create an Adw.ShortcutLabel (Libadwaita >= 1.8) or fall back cleanly to Gtk.ShortcutLabel
 * on GNOME 48 without runtime deprecation issues on GNOME 51.
 *
 * @param {string} accelerator
 * @returns {Gtk.Widget}
 */
function _createShortcutBadge(accelerator) {
    const LabelClass = Adw.ShortcutLabel ?? Gtk.ShortcutLabel;
    return new LabelClass({
        accelerator: accelerator || '',
        disabled_text: 'Disabled',
        valign: Gtk.Align.CENTER,
    });
}

/**
 * Create a crisp, non-interactive pill badge for gesture summaries.
 *
 * @param {string} text
 * @returns {Gtk.Label}
 */
function _createGestureBadge(text) {
    const badge = new Gtk.Label({
        label: text,
        valign: Gtk.Align.CENTER,
    });
    badge.add_css_class('caption-heading');
    badge.add_css_class('dim-label');
    return badge;
}

/**
 * Resolve the Inkwisp app icon gracefully whether installed in hicolor icon theme,
 * loaded directly from a repo checkout, or running in a minimal test environment.
 *
 * @param {Gio.File|null} extensionDir
 * @returns {Gtk.Image}
 */
function _createBrandIcon(extensionDir) {
    const display = Gdk.Display.get_default();
    const iconTheme = display ? Gtk.IconTheme.get_for_display(display) : null;

    if (iconTheme?.has_icon('inkwisp')) {
        return new Gtk.Image({
            icon_name: 'inkwisp',
            pixel_size: 64,
            valign: Gtk.Align.CENTER,
        });
    }

    // Fallback to repo asset path during development checkouts
    const candidatePaths = [];
    if (extensionDir) {
        const repoIcon = extensionDir
            .get_parent()?.get_parent()?.get_parent()
            ?.get_child('assets')
            ?.get_child('icons')
            ?.get_child('hicolor')
            ?.get_child('scalable')
            ?.get_child('apps')
            ?.get_child('inkwisp.svg');
        if (repoIcon)
            candidatePaths.push(repoIcon);
    }

    for (const file of candidatePaths) {
        if (file.query_exists(null)) {
            const img = Gtk.Image.new_from_file(file.get_path());
            img.set_pixel_size(64);
            img.set_valign(Gtk.Align.CENTER);
            return img;
        }
    }

    if (iconTheme?.has_icon('inkwisp-symbolic')) {
        return new Gtk.Image({
            icon_name: 'inkwisp-symbolic',
            pixel_size: 48,
            valign: Gtk.Align.CENTER,
        });
    }

    return new Gtk.Image({
        icon_name: 'audio-input-microphone-symbolic',
        pixel_size: 48,
        valign: Gtk.Align.CENTER,
    });
}

/**
 * Bind an Adw.ComboRow bidirectionally to a string GSettings key with re-entrancy protection.
 *
 * @param {Gio.Settings} settings
 * @param {string} key
 * @param {Adw.ComboRow} row
 * @param {ReadonlyArray<{value: string, label: string}>} options
 * @param {Array<() => void>} cleanups
 */
function _bindStringComboRow(settings, key, row, options, cleanups) {
    const model = Gtk.StringList.new(options.map(opt => opt.label));
    row.set_model(model);

    let syncing = false;

    const syncFromSettings = () => {
        const current = settings.get_string(key);
        const idx = Math.max(0, options.findIndex(opt => opt.value === current));
        if (row.get_selected() !== idx) {
            syncing = true;
            row.set_selected(idx);
            syncing = false;
        }
    };

    syncFromSettings();

    const rowSignalId = row.connect('notify::selected', () => {
        if (syncing)
            return;
        const idx = row.get_selected();
        const chosen = options[idx];
        if (chosen && settings.get_string(key) !== chosen.value)
            settings.set_string(key, chosen.value);
    });

    const settingsSignalId = settings.connect(`changed::${key}`, () => {
        syncFromSettings();
    });

    cleanups.push(() => {
        row.disconnect(rowSignalId);
        settings.disconnect(settingsSignalId);
    });
}

/**
 * Present a modern Libadwaita modal dialog to capture and validate a new GNOME keybinding.
 *
 * @param {Adw.PreferencesWindow} window
 * @param {Gio.Settings} settings
 * @param {(message: string) => void} showToast
 */
function _presentShortcutCaptureDialog(window, settings, showToast) {
    const dialog = new Adw.Dialog({
        title: 'Set Alternative Shortcut',
        content_width: 400,
        content_height: 290,
        can_close: true,
    });

    const toolbarView = new Adw.ToolbarView();
    const headerBar = new Adw.HeaderBar({
        show_start_title_buttons: false,
        show_end_title_buttons: false,
    });

    const cancelButton = new Gtk.Button({label: 'Cancel'});
    cancelButton.connect('clicked', () => dialog.close());
    headerBar.pack_start(cancelButton);

    const disableButton = new Gtk.Button({
        label: 'Disable',
        tooltip_text: 'Clear the alternative shortcut and rely on the Copilot key only',
    });
    disableButton.connect('clicked', () => {
        settings.set_strv('toggle-shortcut', []);
        dialog.close();
        showToast('Alternative shortcut disabled');
    });
    headerBar.pack_end(disableButton);

    toolbarView.add_top_bar(headerBar);

    const contentBox = new Gtk.Box({
        orientation: Gtk.Orientation.VERTICAL,
        spacing: 12,
        halign: Gtk.Align.CENTER,
        valign: Gtk.Align.CENTER,
        margin_top: 24,
        margin_bottom: 24,
        margin_start: 24,
        margin_end: 24,
    });

    const keyIcon = new Gtk.Image({
        icon_name: 'preferences-desktop-keyboard-shortcuts-symbolic',
        pixel_size: 48,
    });
    keyIcon.add_css_class('dim-label');
    contentBox.append(keyIcon);

    const heading = new Gtk.Label({
        label: 'Press a new shortcut',
        wrap: true,
        justify: Gtk.Justification.CENTER,
    });
    heading.add_css_class('title-3');
    contentBox.append(heading);

    const hintLabel = new Gtk.Label({
        label: 'Include Super, Ctrl, or Alt. Press Esc to cancel or Backspace to disable.',
        wrap: true,
        max_width_chars: 38,
        justify: Gtk.Justification.CENTER,
    });
    hintLabel.add_css_class('dim-label');
    contentBox.append(hintLabel);

    const currentList = settings.get_strv('toggle-shortcut').filter(s => s && s.trim().length > 0);
    const currentPreview = _createShortcutBadge(currentList[0] ?? '');
    currentPreview.set_halign(Gtk.Align.CENTER);
    currentPreview.set_margin_top(4);
    contentBox.append(currentPreview);

    const errorLabel = new Gtk.Label({
        label: '',
        wrap: true,
        max_width_chars: 40,
        justify: Gtk.Justification.CENTER,
        visible: false,
    });
    errorLabel.add_css_class('error');
    errorLabel.add_css_class('caption');
    contentBox.append(errorLabel);

    toolbarView.set_content(contentBox);
    dialog.set_child(toolbarView);

    const keyController = new Gtk.EventControllerKey({
        propagation_phase: Gtk.PropagationPhase.CAPTURE,
    });
    keyController.connect('key-pressed', (_ctrl, keyval, _keycode, state) => {
        const result = validateCapturedShortcut(keyval, state);

        if (result.status === 'ignore')
            return Gdk.EVENT_STOP;

        if (result.status === 'cancel') {
            dialog.close();
            return Gdk.EVENT_STOP;
        }

        if (result.status === 'clear') {
            settings.set_strv('toggle-shortcut', []);
            dialog.close();
            showToast('Alternative shortcut disabled');
            return Gdk.EVENT_STOP;
        }

        if (result.status === 'invalid') {
            errorLabel.set_label(result.message ?? 'Invalid shortcut.');
            errorLabel.set_visible(true);
            return Gdk.EVENT_STOP;
        }

        if (result.status === 'valid' && result.accelerator) {
            settings.set_strv('toggle-shortcut', [result.accelerator]);
            dialog.close();
            showToast(`Alternative shortcut set to ${result.displayLabel}`);
            return Gdk.EVENT_STOP;
        }

        return Gdk.EVENT_PROPAGATE;
    });
    dialog.add_controller(keyController);

    dialog.present(window);
}

/**
 * Confirm and reset all Inkwisp Dock preferences to their schema defaults.
 *
 * @param {Adw.PreferencesWindow} window
 * @param {Gio.Settings} settings
 * @param {(message: string) => void} showToast
 */
function _presentResetConfirmDialog(window, settings, showToast) {
    const dialog = new Adw.AlertDialog({
        heading: 'Reset All Preferences?',
        body: 'This restores the physical Copilot key trigger, Super+Alt+V fallback shortcut, dock appearance, delivery mode, and default socket path.',
    });
    dialog.add_response('cancel', 'Cancel');
    dialog.add_response('reset', 'Reset Defaults');
    dialog.set_response_appearance('reset', Adw.ResponseAppearance.DESTRUCTIVE);
    dialog.set_default_response('cancel');
    dialog.set_close_response('cancel');

    dialog.connect('response', (_dlg, response) => {
        if (response !== 'reset')
            return;
        for (const key of ALL_SCHEMA_KEYS)
            settings.reset(key);
        showToast('Preferences restored to defaults');
    });

    dialog.present(window);
}

export default class InkwispPreferences extends ExtensionPreferences {
    /**
     * Populate the native GNOME Shell 51 Libadwaita preferences window.
     *
     * @param {Adw.PreferencesWindow} window
     */
    fillPreferencesWindow(window) {
        const settings = this.getSettings(SCHEMA_ID);
        const cleanups = [];

        window.set_title('Inkwisp');
        window.set_default_size(620, 740);
        window.set_search_enabled(false);

        const showToast = message => {
            if (typeof window.add_toast === 'function')
                window.add_toast(new Adw.Toast({title: message, timeout: 3}));
        };

        const page = new Adw.PreferencesPage({
            title: 'Inkwisp',
            icon_name: 'preferences-system-symbolic',
        });

        // ── Identity Header ─────────────────────────────────────────────────
        const headerGroup = new Adw.PreferencesGroup();
        const brandBox = new Gtk.Box({
            orientation: Gtk.Orientation.VERTICAL,
            spacing: 8,
            halign: Gtk.Align.CENTER,
            margin_top: 4,
            margin_bottom: 4,
        });
        brandBox.append(_createBrandIcon(this.dir ?? null));

        const titleLabel = new Gtk.Label({
            label: 'Inkwisp',
            halign: Gtk.Align.CENTER,
        });
        titleLabel.add_css_class('title-2');
        brandBox.append(titleLabel);

        const subtitleLabel = new Gtk.Label({
            label: 'Offline speech-to-text dock for GNOME Wayland',
            halign: Gtk.Align.CENTER,
            wrap: true,
            justify: Gtk.Justification.CENTER,
        });
        subtitleLabel.add_css_class('dim-label');
        brandBox.append(subtitleLabel);

        headerGroup.add(brandBox);
        page.add(headerGroup);

        // ── 1. Primary Control: Physical ASUS Copilot Key ───────────────────
        const copilotGroup = new Adw.PreferencesGroup({
            title: 'Primary Control',
            description: 'Dictation is driven directly by the physical ASUS Copilot key without interrupting normal typing.',
        });

        const copilotSwitchRow = new Adw.SwitchRow({
            title: 'Physical ASUS Copilot Key',
            subtitle: 'Use the dedicated Copilot key (Super+Shift+F23) as the primary dictation trigger',
        });
        settings.bind(
            'copilot-key-enabled',
            copilotSwitchRow,
            'active',
            Gio.SettingsBindFlags.DEFAULT
        );
        copilotGroup.add(copilotSwitchRow);

        const holdRow = new Adw.ActionRow({
            title: 'Press and Hold',
            subtitle: 'Starts listening immediately; release to transcribe and deliver',
            activatable: false,
        });
        holdRow.add_suffix(_createGestureBadge('Hold'));
        copilotGroup.add(holdRow);

        const doubleTapRow = new Adw.ActionRow({
            title: 'Double-Tap Hands-Free',
            subtitle: 'Starts continuous dictation; double-tap again to finish',
            activatable: false,
        });
        doubleTapRow.add_suffix(_createGestureBadge('2x Tap'));
        copilotGroup.add(doubleTapRow);

        const tapGuardRow = new Adw.ActionRow({
            title: 'Tap and Repeat Protection',
            subtitle: 'Single short taps and key repeats are ignored so accidental noise is never delivered',
            activatable: false,
        });
        tapGuardRow.add_suffix(_createGestureBadge('Built-in'));
        copilotGroup.add(tapGuardRow);

        const syncCopilotDetailSensitivity = () => {
            const enabled = settings.get_boolean('copilot-key-enabled');
            holdRow.set_sensitive(enabled);
            doubleTapRow.set_sensitive(enabled);
            tapGuardRow.set_sensitive(enabled);
        };
        syncCopilotDetailSensitivity();
        const copilotSigId = settings.connect('changed::copilot-key-enabled', syncCopilotDetailSensitivity);
        cleanups.push(() => settings.disconnect(copilotSigId));

        page.add(copilotGroup);

        // ── 2. Optional Alternative Keyboard Shortcut ───────────────────────
        const shortcutGroup = new Adw.PreferencesGroup({
            title: 'Alternative Shortcut',
            description: 'Optional fallback shortcut to toggle dictation when the Copilot key is unavailable.',
        });

        const shortcutRow = new Adw.ActionRow({
            title: 'Toggle Dictation Shortcut',
            subtitle: 'Activate to rebind, or disable to use only the physical Copilot key',
            activatable: true,
        });

        const shortcutSuffixBox = new Gtk.Box({
            orientation: Gtk.Orientation.HORIZONTAL,
            spacing: 8,
            valign: Gtk.Align.CENTER,
        });

        const shortcutBadge = _createShortcutBadge('');
        shortcutSuffixBox.append(shortcutBadge);

        const resetShortcutButton = new Gtk.Button({
            icon_name: 'view-refresh-symbolic',
            valign: Gtk.Align.CENTER,
            tooltip_text: 'Reset to Super+Alt+V',
        });
        resetShortcutButton.add_css_class('flat');
        resetShortcutButton.connect('clicked', () => {
            settings.reset('toggle-shortcut');
            showToast('Alternative shortcut reset to Super+Alt+V');
        });
        shortcutSuffixBox.append(resetShortcutButton);

        shortcutRow.add_suffix(shortcutSuffixBox);
        shortcutRow.connect('activated', () => {
            _presentShortcutCaptureDialog(window, settings, showToast);
        });

        const defaultCanonical = canonicalizeAcceleratorString(DEFAULT_SHORTCUT);
        const syncShortcutUi = () => {
            const list = settings.get_strv('toggle-shortcut').filter(s => s && s.trim().length > 0);
            const activeAccel = list[0] ?? '';
            shortcutBadge.set_accelerator(activeAccel);
            const activeCanonical = canonicalizeAcceleratorString(activeAccel);
            resetShortcutButton.set_visible(activeCanonical !== defaultCanonical);
        };
        syncShortcutUi();
        const shortcutSigId = settings.connect('changed::toggle-shortcut', syncShortcutUi);
        cleanups.push(() => settings.disconnect(shortcutSigId));

        shortcutGroup.add(shortcutRow);
        page.add(shortcutGroup);

        // ── 3. Dock Appearance ──────────────────────────────────────────────
        const dockGroup = new Adw.PreferencesGroup({
            title: 'Dock Appearance',
            description: 'Adjust resting visibility, motion sensitivity, and monitor anchoring for the bottom-center OLED dock.',
        });

        const idleRow = new Adw.ComboRow({
            title: 'When Idle',
            subtitle: 'Show the minimal resting bottom notch or stay completely hidden until active',
        });
        _bindStringComboRow(settings, 'idle-visibility', idleRow, IDLE_VISIBILITY_OPTIONS, cleanups);
        dockGroup.add(idleRow);

        const motionRow = new Adw.ComboRow({
            title: 'Animation Motion',
            subtitle: 'Follow GNOME accessibility settings or force reduced static halftone rendering',
        });
        _bindStringComboRow(settings, 'motion-mode', motionRow, MOTION_MODE_OPTIONS, cleanups);
        dockGroup.add(motionRow);

        const monitorRow = new Adw.ComboRow({
            title: 'Display Placement',
            subtitle: 'Anchor flush bottom-center on the active window display or always on the primary display',
        });
        _bindStringComboRow(settings, 'monitor-mode', monitorRow, MONITOR_MODE_OPTIONS, cleanups);
        dockGroup.add(monitorRow);

        page.add(dockGroup);

        // ── 4. Transcript Delivery & Focus Safety ───────────────────────────
        const deliveryGroup = new Adw.PreferencesGroup({
            title: 'Transcript Delivery',
            description: 'Valid dictation is always copied locally. Automatic pasting is strictly fail-closed.',
        });

        const deliveryRow = new Adw.ComboRow({
            title: 'Delivery Mode',
            subtitle: 'Paste into the confirmed original editable target or strictly copy to the clipboard',
        });
        _bindStringComboRow(settings, 'delivery-mode', deliveryRow, DELIVERY_MODE_OPTIONS, cleanups);
        deliveryGroup.add(deliveryRow);

        const safetyRow = new Adw.ActionRow({
            title: 'Focus and Terminal Paste Safety',
            subtitle: 'Uses Ctrl+Shift+V in terminals and Ctrl+V in standard text fields only when the original focused editable target is verified. Falls back to copy-only if focus changes, is ambiguous, or is non-editable; password prompts and the lock screen always cancel without copying.',
            activatable: false,
        });
        safetyRow.add_suffix(_createGestureBadge('Always On'));
        deliveryGroup.add(safetyRow);

        page.add(deliveryGroup);

        // ── 5. Advanced (Collapsed by Default) ──────────────────────────────
        const advancedGroup = new Adw.PreferencesGroup();
        const advancedExpander = new Adw.ExpanderRow({
            title: 'Advanced',
            subtitle: 'Custom daemon socket path and preference reset',
            expanded: false,
        });

        const socketRow = new Adw.EntryRow({
            title: 'Control Socket Override',
            show_apply_button: true,
        });
        socketRow.set_tooltip_text(
            'Leave empty to use $XDG_RUNTIME_DIR/inkwisp/control.sock (or INKWISP_SOCKET).'
        );

        let syncingSocket = false;
        const syncSocketUi = () => {
            const current = settings.get_string('socket-path');
            if (socketRow.get_text() !== current) {
                syncingSocket = true;
                socketRow.set_text(current);
                syncingSocket = false;
            }
            socketRow.remove_css_class('error');
        };
        syncSocketUi();

        const socketApplyId = socketRow.connect('apply', () => {
            if (syncingSocket)
                return;
            const check = validateSocketPath(socketRow.get_text());
            if (!check.valid) {
                socketRow.add_css_class('error');
                showToast(check.message ?? 'Invalid socket path');
                return;
            }
            socketRow.remove_css_class('error');
            if (settings.get_string('socket-path') !== check.value)
                settings.set_string('socket-path', check.value);
            if (socketRow.get_text() !== check.value) {
                syncingSocket = true;
                socketRow.set_text(check.value);
                syncingSocket = false;
            }
            showToast(check.value ? 'Custom socket path saved' : 'Using default runtime socket path');
        });

        const socketSigId = settings.connect('changed::socket-path', syncSocketUi);
        cleanups.push(() => {
            socketRow.disconnect(socketApplyId);
            settings.disconnect(socketSigId);
        });
        advancedExpander.add_row(socketRow);

        const resetAllRow = new Adw.ActionRow({
            title: 'Reset All Preferences',
            subtitle: 'Restore default Copilot trigger, shortcut, dock, and delivery settings',
            activatable: false,
        });
        const resetAllButton = new Gtk.Button({
            label: 'Reset',
            valign: Gtk.Align.CENTER,
        });
        resetAllButton.add_css_class('destructive-action');
        resetAllButton.connect('clicked', () => {
            _presentResetConfirmDialog(window, settings, showToast);
        });
        resetAllRow.add_suffix(resetAllButton);
        advancedExpander.add_row(resetAllRow);

        advancedGroup.add(advancedExpander);
        page.add(advancedGroup);

        window.add(page);

        // Keep cleanup lifecycle deterministic when the preferences dialog closes
        let cleanedUp = false;
        const runCleanups = () => {
            if (cleanedUp)
                return;
            cleanedUp = true;
            for (const fn of cleanups) {
                try {
                    fn();
                } catch {
                    // ignore already-disposed signal targets during teardown
                }
            }
            cleanups.length = 0;
        };
        window.connect('close-request', () => {
            runCleanups();
            return false;
        });
        window.connect('destroy', runCleanups);
    }
}
