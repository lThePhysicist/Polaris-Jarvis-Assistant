import os
import subprocess
from polaris.skills.base import Skill, Result

class LaunchHand3D(Skill):
    name = "hand3d.launch"
    risk = "none"
    description = "Start the hand-gesture 3D model viewer (hand3d project)"

    def __init__(self, cfg):
        self.dir, self.py = cfg.HAND3D_DIR, cfg.HAND3D_PYTHON
        self._proc = None

    def describe(self, args):
        return "I'll start the 3D hand viewer."

    def run(self, args):
        if args.get("close"):
            return self.close()
        if self._proc is not None and self._proc.poll() is None:
            return Result(True, "The viewer is already open.")
        if not (os.path.exists(self.py) and os.path.isdir(self.dir)):
            return Result(False, "I couldn't find the hand3d folder. Check the path in the settings.")
        self._proc = subprocess.Popen([self.py, "main.py"], cwd=self.dir)
        return Result(True, "Starting the viewer.")

    def close(self):
        from polaris.skills import winutil
        closed = False
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            closed = True
        for hwnd, title, pid in winutil.list_windows():         # also one started by hand
            if title.strip() == "Hand3D":
                winutil.post_close(hwnd)
                closed = True
        return Result(True, "Viewer closed.") if closed else Result(True, "The viewer isn't open.")
# ---------------- voice control of the running viewer (local UDP, 127.0.0.1 only) ----------------
import json
import socket

PORT = 47321

def send(cmd, arg=None, timeout=1.5):
    """Sends one command to hand3d and returns its state dict, or None if the viewer is not running."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        s.sendto(json.dumps({"cmd": cmd, "arg": arg}).encode("utf-8"), ("127.0.0.1", PORT))
        return json.loads(s.recvfrom(65535)[0].decode("utf-8"))
    except (OSError, ValueError):
        return None
    finally:
        s.close()

_SAY = {"explode": "Exploding the model.", "collapse": "Putting it back together.", "next_model": "Next model.",
        "prev_model": "Previous model.", "reset": "View reset.", "explode_mode": "Explode mode changed.",
        "wireframe": "Wireframe toggled.", "mode": "Mode switched.", "wear": "Wrist mode toggled.",
        "lock": "Done.", "scale": "Done.", "rotate": "Rotating.",
        "exhibit": "Laying out every part for you.", "section": "Section view.", "clear_drawing": "Drawing cleared.",
        "snapshot": "Snapshot saved."}

class ViewerCommand(Skill):
    name = "viewer.cmd"
    description = ("Control the open hand3d 3D viewer: explode/collapse, next/prev model, select part, ruler, "
                   "wireframe, rotate, scale, wrist (wear) mode, reset")
    risk = "none"
    params = {"cmd": "explode|collapse|next_model|prev_model|select|ruler|wireframe|rotate|scale|wear|mode|reset|lock",
              "arg": "optional: part name / next / prev, true/false, [x,y,z] degrees, scale factor"}

    def run(self, args):
        cmd, arg = args.get("cmd", ""), args.get("arg")
        st = send(cmd, arg)
        if st is None:
            return Result(False, "The viewer isn't open. Say 'open viewer' first.")
        if not st.get("ok"):
            return Result(False, st.get("error", "The viewer didn't accept that."))
        if cmd == "select":
            sel = st.get("selected")
            if not sel:
                return Result(True, "Selection cleared.")
            z = st.get("selected_size") or {}
            return Result(True, f"Selected {sel}. About {z.get('length')} by {z.get('diameter')} {st['unit']}.")
        if cmd == "load":
            return Result(True, f"Loading {st.get('loading_name', arg)}.")
        if cmd == "draw":
            return Result(True, "Drawing mode. Point with your index finger to draw." if st.get("drawing") else "Drawing mode off.")
        if cmd == "measure":
            return Result(True, "Measuring mode. Pinch at the first point, then at the second." if st.get("measuring")
                          else (f"Measured {st['measured']} {st['unit'] if st.get('size_known') else 'units'}." if st.get("measured") else "Measuring off."))
        if cmd == "section" and st.get("section") is None:
            return Result(True, "Section view off.")
        if cmd == "set_size":
            return Result(True, f"Got it. {st['model']} is {arg:g} millimeters on its longest side. I'll remember that.")
        if cmd == "ruler":
            return Result(True, "Ruler on." if st.get("ruler") else "Ruler off.")
        return Result(True, _SAY.get(cmd, "Done."))

class ViewerInspect(Skill):
    name = "viewer.inspect"
    description = "Describe or analyze the model open in the 3D viewer (parts, dimensions, what it is, how it works)"
    risk = "none"
    slow = True
    params = {"question": "what the user wants to know about the model"}

    def __init__(self, llm, show):
        self.llm, self.show = llm, show

    def run(self, args):
        import time
        q = (args.get("question") or "").lower()
        if args.get("exhibit", True) and not any(w in q for w in ("dimension", "how big", "size")):
            send("exhibit", True)                      # lay the parts out like an exhibition while I talk
            time.sleep(0.4)
        st = send("status")
        if st is None:
            return Result(False, "The viewer isn't open. Say 'open viewer' first.")
        z, u = st["size"], st["unit"]
        ps = st.get("part_sizes") or []
        if st.get("size_known"):
            sizes_txt = "; ".join(f"{p['name']} {p['mm']} {u}" for p in ps[:25])
        else:
            sizes_txt = ("Real scale unknown, sizes are relative: x = the most common part size. "
                         + "; ".join(f"{p['name']} {p['x']}x" for p in ps[:25]))
        known = st.get("size_known")
        b = z["box"]
        dims = (f"Bounding box {b[0]} x {b[1]} x {b[2]} {u}, length {z['length']} {u}, diameter {z['diameter']} {u}"
                if known else f"Proportions {1:g} : {b[1] / max(b[0], 1e-9):.2f} : {b[2] / max(b[0], 1e-9):.2f} (width : height : depth)")
        facts = (f"Model: {st['model']} ({st['part_count']} parts, {st['triangles']:,} triangles). "
                 f"{dims}; overall shape {z['kind'].lower()}. Selected part: {st.get('selected') or 'none'}"
                 + (f" ({st['selected_size']['length']} x {st['selected_size']['diameter']} {u})" if known and st.get("selected_size") else "")
                 + ". Part sizes (longest side): " + sizes_txt
                 + ("" if known else ". The real-world scale is unknown: describe sizes only relative to x "
                    "(e.g. 'the ring is about twice the reference part'), never in millimeters; at the end say in one "
                    "short phrase that telling the real size gives millimeters."))
        q = (args.get("question") or "Describe this model and its parts.").strip()
        say = ""
        try:
            if self.llm.available():
                say = self.llm.chat([
                    {"role": "system", "content": "You are JARVIS inspecting a 3D model for an engineer. Use only the "
                     "facts given; when you infer what the object or a part does, say it's an inference. Answer in "
                     "2-4 short spoken sentences, no lists, no markdown."},
                    {"role": "user", "content": f"Facts: {facts}\nQuestion: {q}"}], num_predict=220).strip()
        except Exception:
            say = ""
        if not say:
            say = f"This is {st['model']}, {st['part_count']} parts. They're laid out on screen with their sizes."
        self.show({"kind": "info", "title": f"Inspect // {st['model']}", "text": facts})
        return Result(True, say)


class ViewerLook(Skill):
    name = "viewer.look"
    description = "Look at the 3D viewer screen (and what the user drew on it) and describe it"
    risk = "none"
    slow = True
    params = {"question": "what to look for"}

    def __init__(self, llm):
        self.llm = llm

    def run(self, args):
        import os
        import time
        st = send("snapshot")
        if st is None:
            return Result(False, "The viewer isn't open.")
        path = st.get("path", "")
        last = -1
        for _ in range(40):                            # wait until the PNG is completely written
            size = os.path.getsize(path) if os.path.exists(path) else -1
            if size > 0 and size == last:
                break
            last = size
            time.sleep(0.1)
        else:
            return Result(False, "I couldn't capture the viewer.")
        q = (args.get("question") or "What do you see?").strip()
        drew = st.get("strokes", 0) > 0
        prompt = (f"This is a screenshot of a holographic 3D model viewer showing the model '{st['model']}' "
                  f"({st['part_count']} parts: {', '.join(st['parts'][:15])}). "
                  + ("The orange freehand lines were drawn by the user to mark something; focus on what they mark. " if drew else "")
                  + f"Answer in 2-3 short spoken sentences, no markdown. Question: {q}")
        out = ""
        for attempt in (1, 2):
            try:
                out = self.llm.look(prompt, path).strip()
                break
            except Exception as e:
                import logging
                logging.getLogger("polaris.viewer").warning("vision failed (%s): %s", attempt, e)
                time.sleep(0.5)
        if not out:
            return Result(False, "My vision model isn't available. Run: ollama pull qwen2.5vl:3b")
        return Result(True, out)
