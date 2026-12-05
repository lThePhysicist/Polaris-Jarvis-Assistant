"""Desktop / system-admin tools for the agent and Telegram: screenshot, system status, network overview.
All read-only except the screenshot file they write to Pictures\\Polaris."""
import os
import time
from datetime import datetime

import psutil

SHOT_DIR = os.path.join(os.path.expanduser("~"), "Pictures", "Polaris")


def take_screenshot(max_width=1920):
    """Captures all screens -> PNG in Pictures\\Polaris (downscaled to max_width). Returns {"ok", "path", "size"}."""
    try:
        from polaris.skills.keyinput import grab as _grab
        os.makedirs(SHOT_DIR, exist_ok=True)
        img = _grab(all_screens=True)
        if img.width > max_width:
            img = img.resize((max_width, round(img.height * max_width / img.width)))
        path = os.path.join(SHOT_DIR, datetime.now().strftime("screenshot_%Y%m%d_%H%M%S.png"))
        img.save(path, optimize=True)
        return {"ok": True, "path": path, "size": f"{img.width}x{img.height}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _gb(n):
    return round(n / 1024 ** 3, 1)


def system_status(top=5):
    """CPU, memory, disks, battery, uptime and the busiest processes."""
    try:
        procs = list(psutil.process_iter(["pid", "name", "memory_info"]))
        for p in procs:                                  # prime per-process cpu counters
            try:
                p.cpu_percent(None)
            except psutil.Error:
                pass
        cpu = psutil.cpu_percent(interval=0.5)
        rows = []
        for p in procs:
            if p.info["pid"] == 0:                           # "System Idle Process" = idle CPU, not a process
                continue
            try:
                rows.append({"pid": p.info["pid"], "name": p.info["name"], "cpu": p.cpu_percent(None),
                             "mem_mb": round((p.info["memory_info"].rss if p.info["memory_info"] else 0) / 2 ** 20)})
            except psutil.Error:
                pass
        vm = psutil.virtual_memory()
        disks = []
        for part in psutil.disk_partitions(all=False):
            try:
                u = psutil.disk_usage(part.mountpoint)
                disks.append({"drive": part.mountpoint, "used_pct": u.percent, "free_gb": _gb(u.free)})
            except (PermissionError, OSError):
                pass
        bat = psutil.sensors_battery()
        up = time.time() - psutil.boot_time()
        return {
            "cpu_pct": cpu, "cores": psutil.cpu_count(),
            "memory": {"used_pct": vm.percent, "used_gb": _gb(vm.used), "total_gb": _gb(vm.total)},
            "disks": disks,
            "battery": {"pct": round(bat.percent), "plugged": bat.power_plugged} if bat else None,
            "uptime": f"{int(up // 86400)}d {int(up % 86400 // 3600)}h {int(up % 3600 // 60)}m",
            "top_cpu": sorted(rows, key=lambda r: -r["cpu"])[:top],
            "top_memory": sorted(rows, key=lambda r: -r["mem_mb"])[:top],
        }
    except Exception as e:
        return {"error": str(e)}


def network_overview(limit=15):
    """Listening ports and established outbound connections with their processes (a quick 'who talks to whom')."""
    try:
        names = {}

        def pname(pid):
            if pid not in names:
                try:
                    names[pid] = psutil.Process(pid).name() if pid else "System"
                except psutil.Error:
                    names[pid] = "?"
            return names[pid]

        listening, established, per_proc = [], [], {}
        for c in psutil.net_connections(kind="inet"):
            if c.status == psutil.CONN_LISTEN and c.laddr:
                listening.append({"port": c.laddr.port, "addr": c.laddr.ip, "process": pname(c.pid), "pid": c.pid})
            elif c.status == psutil.CONN_ESTABLISHED and c.raddr:
                n = pname(c.pid)
                per_proc[n] = per_proc.get(n, 0) + 1
                established.append({"process": n, "remote": f"{c.raddr.ip}:{c.raddr.port}", "local_port": c.laddr.port})
        seen, uniq = set(), []
        for l in sorted(listening, key=lambda x: x["port"]):
            k = (l["port"], l["addr"])
            if k not in seen:
                seen.add(k)
                uniq.append(l)
        exposed = [l for l in uniq if l["addr"] not in ("127.0.0.1", "::1")]
        return {
            "listening_count": len(uniq),
            "exposed_to_network": exposed[:limit],          # listening on 0.0.0.0 / LAN, reachable from outside
            "localhost_only_count": len(uniq) - len(exposed),
            "established_count": len(established),
            "connections_per_process": dict(sorted(per_proc.items(), key=lambda kv: -kv[1])[:limit]),
            "sample_established": established[:limit],
        }
    except Exception as e:
        return {"error": str(e)}


def _tool(name, desc):
    return {"type": "function", "function": {"name": name, "description": desc,
                                             "parameters": {"type": "object", "properties": {}}}}


SCREENSHOT_TOOL = _tool("take_screenshot", "Take a screenshot of the user's PC screens and save it; returns the file path.")
STATUS_TOOL = _tool("system_status", "PC health: CPU, memory, disks, battery, uptime and the busiest processes.")
NETWORK_TOOL = _tool("network_overview", "Security overview of this PC's network: listening ports (which are exposed "
                                         "to the LAN) and active connections per process.")
