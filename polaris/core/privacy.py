"""Privacy mode: when on, NOTHING can leave this computer. Every network connection except to this machine
itself (Ollama on localhost) is refused at the socket level, whatever library tries it.
Audio, transcripts, notes and passwords never leave the PC even when privacy mode is off: speech recognition,
wake word, the LLM and the voice all run locally. Off, only things you explicitly ask for go online
(web search, Wikipedia, maps, news, weather) and they send only the search words."""
import ipaddress
import logging
import socket

log = logging.getLogger("polaris.privacy")
_orig_connect = socket.socket.connect
_orig_connect_ex = socket.socket.connect_ex
_orig_getaddrinfo = socket.getaddrinfo
_on = False

def _local(host):
    if host in ("localhost", "", None):
        return True
    try:
        return ipaddress.ip_address(str(host).split("%")[0]).is_loopback
    except ValueError:
        return False

def _guard_connect(self, address, *a):
    if _on and isinstance(address, tuple) and not _local(address[0]):
        raise ConnectionRefusedError("Privacy mode: network blocked")
    return _orig_connect(self, address, *a)

def _guard_connect_ex(self, address, *a):
    if _on and isinstance(address, tuple) and not _local(address[0]):
        return 111
    return _orig_connect_ex(self, address, *a)

def _guard_getaddrinfo(host, *a, **k):
    if _on and not _local(host):
        raise socket.gaierror("Privacy mode: network blocked")
    return _orig_getaddrinfo(host, *a, **k)

socket.socket.connect = _guard_connect
socket.socket.connect_ex = _guard_connect_ex
socket.getaddrinfo = _guard_getaddrinfo

def set_private(on: bool):
    global _on
    _on = bool(on)
    log.info("privacy mode %s", "ON: network blocked" if _on else "off")

def is_private() -> bool:
    return _on
