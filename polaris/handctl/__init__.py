"""Touch-free stage control: starts the hand tracker while the stage is visible and forwards hand keypoints
to the stage page (P.hand). Camera frames never leave the tracker process."""
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time

log = logging.getLogger("polaris.handctl")
PORT = 47330

class HandControl:
    def __init__(self, cfg, emit):
        self.cfg, self.emit = cfg, emit                   # emit(json_str) -> stage (Qt thread-safe signal)
        self.enabled = bool(getattr(cfg, "HAND_CONTROL", True))
        self._proc, self._run = None, False
        self._rx = None

    def available(self):
        return os.path.exists(self.cfg.HAND3D_PYTHON) and os.path.isdir(self.cfg.HAND3D_DIR)

    def _viewer_running(self):
        from polaris.skills import winutil
        return any(t.strip() == "Hand3D" for _, t, _ in winutil.list_windows())

    def start(self):
        if not self.enabled or self._run or not self.available():
            return False
        if self._viewer_running():                       # the 3D viewer owns the camera
            log.info("hand control: 3D viewer is using the camera")
            return False
        self._run = True
        self._rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._rx.bind(("127.0.0.1", PORT))
        self._rx.settimeout(0.5)
        server = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tracker_server.py")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen([self.cfg.HAND3D_PYTHON, server, self.cfg.HAND3D_DIR, str(PORT)],
                                      cwd=self.cfg.HAND3D_DIR, creationflags=flags,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        threading.Thread(target=self._loop, daemon=True, name="handctl").start()
        threading.Thread(target=self._beat, daemon=True, name="handbeat").start()
        log.info("hand control on")
        return True

    def stop(self):
        if not self._run:
            return
        self._run = False
        try:
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b"stop", ("127.0.0.1", PORT + 1))
        except OSError:
            pass
        p = self._proc
        if p is not None:
            try:
                p.wait(2)
            except subprocess.TimeoutExpired:
                p.kill()
        self._proc = None
        self.emit(json.dumps({"hands": [], "off": True}))
        log.info("hand control off")

    def _beat(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        while self._run:
            try:
                s.sendto(b"beat", ("127.0.0.1", PORT + 1))
            except OSError:
                pass
            time.sleep(1.0)

    def _loop(self):
        last = 0.0
        try:
            while self._run:
                try:
                    data, _ = self._rx.recvfrom(65535)
                except socket.timeout:
                    if self._proc is not None and self._proc.poll() is not None:
                        log.warning("hand tracker exited (camera busy?)")
                        self._run = False
                    continue
                now = time.time()
                if now - last >= 1 / 40:                      # cap at ~40 updates/s to the page
                    last = now
                    self.emit(data.decode("utf-8"))
        finally:
            self._rx.close()

from polaris.skills.base import Skill, Result

class HandControlSkill(Skill):
    name = "ui.hands"
    description = "Turn touch-free hand control of the stage on or off (camera hand tracking, no video shown)"
    risk = "none"
    params = {"on": "true or false"}

    def __init__(self, hc, stage_visible, on_stage):
        self.hc, self.stage_visible, self.on_stage = hc, stage_visible, on_stage

    def run(self, args):
        on = str(args.get("on", "true")).lower() not in ("false", "0", "off", "no")
        self.hc.enabled = on
        if not on:
            self.hc.stop()
            return Result(True, "Hand control off.")
        if not self.hc.available():
            return Result(False, "I need the hand3d project for hand tracking.")
        if not self.stage_visible():
            self.on_stage(True)                  # starting the stage starts tracking
        elif not self.hc.start():
            return Result(False, "The camera is busy. Close the 3D viewer first.")
        return Result(True, "Hand control on. Pinch to grab a card, swipe to change it.")
