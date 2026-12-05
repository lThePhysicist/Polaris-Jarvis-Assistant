// Polaris shell bridge: gives Jarvis what Wayland hides from normal programs.
// D-Bus: bus org.gnome.Shell, object /org/polaris/Shell, interface org.polaris.Shell.
// Windows (list/focus/close/move), screenshots, clipboard, keyboard/mouse input, global hotkeys.
// Only a small, stable part of the Mutter/Shell API is used, every call is guarded, so a GNOME
// update degrades one feature instead of breaking the extension (Python falls back per call).
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';
import Clutter from 'gi://Clutter';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const VERSION = 1;
const IFACE = `<node><interface name="org.polaris.Shell">
  <method name="Version"><arg type="u" direction="out"/></method>
  <method name="ListWindows"><arg type="s" direction="out"/></method>
  <method name="FocusedWindow"><arg type="s" direction="out"/></method>
  <method name="WindowAction"><arg type="t" direction="in"/><arg type="s" direction="in"/><arg type="b" direction="out"/></method>
  <method name="MoveResize"><arg type="t" direction="in"/><arg type="i" direction="in"/><arg type="i" direction="in"/>
    <arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="b" direction="out"/></method>
  <method name="WorkArea"><arg type="s" direction="out"/></method>
  <method name="Screenshot"><arg type="s" direction="in"/><arg type="i" direction="in"/><arg type="i" direction="in"/>
    <arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="b" direction="out"/></method>
  <method name="GetClipboard"><arg type="s" direction="out"/></method>
  <method name="SetClipboard"><arg type="s" direction="in"/></method>
  <method name="Key"><arg type="u" direction="in"/><arg type="b" direction="in"/></method>
  <method name="PointerMove"><arg type="d" direction="in"/><arg type="d" direction="in"/></method>
  <method name="PointerButton"><arg type="u" direction="in"/><arg type="b" direction="in"/></method>
  <method name="Scroll"><arg type="i" direction="in"/></method>
  <method name="GrabAccelerators"><arg type="as" direction="in"/><arg type="as" direction="out"/></method>
  <signal name="Accelerator"><arg type="s"/></signal>
</interface></node>`;

const now = () => GLib.get_monotonic_time();
const time = () => global.get_current_time();

function info(w) {
    const r = w.get_frame_rect();
    return {
        id: w.get_id(), title: w.get_title() || '', pid: w.get_pid(), wm_class: w.get_wm_class() || '',
        x: r.x, y: r.y, w: r.width, h: r.height, minimized: w.minimized,
        focused: global.display.focus_window === w,
    };
}

function normalWindows() {
    return global.get_window_actors().map(a => a.meta_window)
        .filter(w => w && w.get_window_type() === Meta.WindowType.NORMAL && !w.is_skip_taskbar());
}

function call(fn) {
    try {
        fn();
        return true;
    } catch (e) {
        console.warn(`polaris-shell: ${e}`);
        return false;
    }
}

class Bridge {
    constructor() {
        const seat = Clutter.get_default_backend().get_default_seat();
        this._kbd = seat.create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
        this._ptr = seat.create_virtual_device(Clutter.InputDeviceType.POINTER_DEVICE);
        this._accels = new Map();
        this._accelId = global.display.connect('accelerator-activated', (_d, action) => {
            const a = this._accels.get(action);
            if (a && this.dbus)
                this.dbus.emit_signal('Accelerator', new GLib.Variant('(s)', [a]));
        });
    }

    destroy() {
        this._ungrab();
        global.display.disconnect(this._accelId);
        this._kbd = this._ptr = null;
    }

    _win(id) {
        return normalWindows().find(w => String(w.get_id()) === String(id)) || null;
    }

    Version() {
        return VERSION;
    }

    ListWindows() {
        return JSON.stringify(normalWindows().map(info));
    }

    FocusedWindow() {
        const w = global.display.focus_window;
        return JSON.stringify(w ? info(w) : null);
    }

    WindowAction(id, action) {
        const w = this._win(id);
        if (!w)
            return false;
        return call(() => {
            switch (action) {
            case 'activate': {
                const ws = w.get_workspace();
                if (ws)
                    ws.activate_with_focus(w, time());
                else
                    w.activate(time());
                break;
            }
            case 'close': w.delete(time()); break;
            case 'minimize': w.minimize(); break;
            case 'maximize':
                if (Meta.MaximizeFlags) w.maximize(Meta.MaximizeFlags.BOTH); else w.maximize();
                break;
            case 'restore':
                if (w.minimized) w.unminimize();
                if (w.is_fullscreen()) w.unmake_fullscreen();
                if (Meta.MaximizeFlags) w.unmaximize(Meta.MaximizeFlags.BOTH); else w.unmaximize();
                w.activate(time());
                break;
            default: throw new Error(`unknown action ${action}`);
            }
        });
    }

    MoveResize(id, x, y, width, height) {
        const w = this._win(id);
        return !!w && call(() => {
            if (Meta.MaximizeFlags) w.unmaximize(Meta.MaximizeFlags.BOTH); else w.unmaximize();
            w.move_resize_frame(true, x, y, width, height);
        });
    }

    WorkArea() {
        const w = global.display.focus_window;
        const mon = w ? w.get_monitor() : Main.layoutManager.primaryIndex;
        const r = Main.layoutManager.getWorkAreaForMonitor(mon);
        return JSON.stringify({x: r.x, y: r.y, w: r.width, h: r.height});
    }

    // width <= 0: whole desktop. Written as PNG to `path`.
    ScreenshotAsync([path, x, y, width, height], inv) {
        try {
            const stream = Gio.File.new_for_path(path).replace(null, false, Gio.FileCreateFlags.NONE, null);
            const shooter = new Shell.Screenshot();
            const done = (obj, res, finish) => {
                let ok = true;
                try {
                    obj[finish](res);
                } catch (e) {
                    console.warn(`polaris-shell screenshot: ${e}`);
                    ok = false;
                }
                stream.close(null);
                inv.return_value(new GLib.Variant('(b)', [ok]));
            };
            if (width > 0)
                shooter.screenshot_area(x, y, width, height, stream, (o, r) => done(o, r, 'screenshot_area_finish'));
            else
                shooter.screenshot(false, stream, (o, r) => done(o, r, 'screenshot_finish'));
        } catch (e) {
            inv.return_dbus_error('org.polaris.Shell.Error', String(e));
        }
    }

    GetClipboardAsync(_params, inv) {
        St.Clipboard.get_default().get_text(St.ClipboardType.CLIPBOARD,
            (_c, text) => inv.return_value(new GLib.Variant('(s)', [text || ''])));
    }

    SetClipboard(text) {
        St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, text);
    }

    Key(keysym, pressed) {
        this._kbd.notify_keyval(now(), keysym, pressed ? Clutter.KeyState.PRESSED : Clutter.KeyState.RELEASED);
    }

    PointerMove(x, y) {
        this._ptr.notify_absolute_motion(now(), x, y);
    }

    PointerButton(button, pressed) {
        this._ptr.notify_button(now(), button,
            pressed ? Clutter.ButtonState.PRESSED : Clutter.ButtonState.RELEASED);
    }

    // ticks > 0 = up, < 0 = down
    Scroll(ticks) {
        const dir = ticks > 0 ? Clutter.ScrollDirection.UP : Clutter.ScrollDirection.DOWN;
        for (let i = 0; i < Math.abs(ticks); i++)
            this._ptr.notify_discrete_scroll(now(), dir, Clutter.ScrollSource.WHEEL);
    }

    // Replaces all previous grabs. Accelerators in GTK syntax, e.g. "<Control><Shift>F8".
    // Returns the ones that could be grabbed (another app may own a combination).
    GrabAccelerators(accels) {
        this._ungrab();
        const ok = [];
        for (const a of accels) {
            const action = global.display.grab_accelerator(a, Meta.KeyBindingFlags.NONE);
            if (action === Meta.KeyBindingAction.NONE)
                continue;
            Main.wm.allowKeybinding(Meta.external_binding_name_for_action(action), Shell.ActionMode.ALL);
            this._accels.set(action, a);
            ok.push(a);
        }
        return ok;
    }

    _ungrab() {
        for (const action of this._accels.keys()) {
            call(() => {
                global.display.ungrab_accelerator(action);
                Main.wm.allowKeybinding(Meta.external_binding_name_for_action(action), Shell.ActionMode.NONE);
            });
        }
        this._accels.clear();
    }
}

export default class PolarisShell extends Extension {
    enable() {
        this._bridge = new Bridge();
        this._bridge.dbus = Gio.DBusExportedObject.wrapJSObject(IFACE, this._bridge);
        this._bridge.dbus.export(Gio.DBus.session, '/org/polaris/Shell');
    }

    disable() {
        this._bridge.dbus.unexport();
        this._bridge.destroy();
        this._bridge = null;
    }
}
