"""Hand tracking for touch-free stage control. Runs in the hand3d virtualenv (it has MediaPipe) and reuses
hand3d's camera + tracker. Sends ONLY hand keypoints (no image) to 127.0.0.1, ~30 times a second.
The camera picture is never shown, saved or sent anywhere. Exits when Jarvis stops sending heartbeats.

Usage (started by Jarvis):  <hand3d python> tracker_server.py <hand3d dir> <port>"""
import json
import os
import socket
import sys
import time

def main():
    h3d, port = sys.argv[1], int(sys.argv[2])
    sys.path.insert(0, h3d)
    os.chdir(h3d)
    from tracking.camera import Camera
    from tracking.hand_tracker import HandTracker
    import config

    cam = Camera(config.CAM_INDEX, config.CAM_W, config.CAM_H, False)
    if not getattr(cam, "ok", True):
        print("camera unavailable", flush=True)
        return
    tracker = HandTracker()
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ctl = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ctl.bind(("127.0.0.1", port + 1))
    ctl.setblocking(False)
    last_beat = time.time()
    try:
        while time.time() - last_beat < 3.0:                  # Jarvis heartbeats every second
            try:
                while True:
                    msg, _ = ctl.recvfrom(64)
                    if msg == b"stop":
                        return
                    last_beat = time.time()
            except BlockingIOError:
                pass
            frame = cam.read()
            if frame is None:
                time.sleep(0.01)
                continue
            hands = tracker.process(frame)
            data = {"t": time.time(), "hands": [{
                "id": h.slot, "label": h.label, "tip": [round(float(h.tip[0]), 4), round(float(h.tip[1]), 4)],
                "pos": [round(float(h.pos[0]), 4), round(float(h.pos[1]), 4)],
                "palm": [round(float(h.palm[0]), 4), round(float(h.palm[1]), 4)],
                "pinch": bool(h.pinching), "pose": h.pose} for h in hands]}
            out.sendto(json.dumps(data).encode(), ("127.0.0.1", port))
    finally:
        cam.release()

if __name__ == "__main__":
    main()
