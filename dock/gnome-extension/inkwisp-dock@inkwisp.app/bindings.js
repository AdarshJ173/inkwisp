// Shared by GNOME preferences and the standalone GTK window.
import Adw from 'gi://Adw?version=1';
import Gdk from 'gi://Gdk?version=4.0';
import Gtk from 'gi://Gtk?version=4.0';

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

    // Explicitly protect the primary Copilot key (F23 / XF86Assistant) from clashes
    if (normalizedKeyval === Gdk.KEY_F23 || normalizedKeyval === Gdk.KEY_Assistant) {
        return {
            status: 'invalid',
            message: 'Reserved for the Copilot key. Choose a different combination.',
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
export function _createShortcutBadge(accelerator) {
    const LabelClass = Adw.ShortcutLabel ?? Gtk.ShortcutLabel;
    return new LabelClass({
        accelerator: accelerator || '',
        disabled_text: 'Disabled',
        valign: Gtk.Align.CENTER,
    });
}

/**
 * Present a modern Libadwaita modal dialog to capture and validate a new GNOME keybinding.
 *
 * @param {Adw.PreferencesWindow} window
 * @param {Gio.Settings} settings
 * @param {(message: string) => void} showToast
 */
export function _presentShortcutCaptureDialog(window, settings, showToast) {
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
