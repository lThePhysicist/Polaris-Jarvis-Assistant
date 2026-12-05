"""Spotify Premium voice control (play anything, like, add to playlist, queue, shuffle)."""
from polaris.skills.base import Skill, Result

def _sp():
    from polaris.spotify import SPOTIFY
    return SPOTIFY

_NOT = "Spotify isn't connected yet. Run: python -m polaris.spotify login"

class SpotifyPlay(Skill):
    name = "spotify.play"
    description = "Play a song, artist, album or playlist on Spotify"
    risk = "none"
    params = {"query": "what to play", "type": "track|artist|album|playlist"}

    def run(self, args):
        sp = _sp()
        if not sp.enabled:
            return Result(False, _NOT)
        kind = args.get("type") or "track"
        try:
            what = sp.play(args.get("query", ""), kind if kind in ("track", "artist", "album", "playlist") else "track")
        except Exception as e:
            return Result(False, f"Spotify said: {str(e)[:80]}")
        return Result(True, f"Playing {what}." if what else "I couldn't find that on Spotify.")

class SpotifyControl(Skill):
    name = "spotify.control"
    description = "Spotify: like the current song, add it to a playlist, queue a song, shuffle on/off, what's playing"
    risk = "none"
    params = {"action": "like|unlike|add_to_playlist|queue|shuffle_on|shuffle_off|current", "arg": "playlist name or song"}

    def run(self, args):
        sp = _sp()
        if not sp.enabled:
            return Result(False, _NOT)
        a, arg = args.get("action", ""), args.get("arg") or ""
        try:
            if a == "current":
                it = sp.current()
                return Result(True, f"{it['name']} by {', '.join(x['name'] for x in it['artists'][:2])}." if it else "Nothing is playing.")
            if a == "queue":
                t = sp.search(arg, "track")
                if not t:
                    return Result(False, "I couldn't find that song.")
                sp.api("POST", "/me/player/queue", query={"uri": t["uri"]})
                return Result(True, f"Queued {t['name']}.")
            if a in ("shuffle_on", "shuffle_off"):
                sp.api("PUT", "/me/player/shuffle", query={"state": "true" if a == "shuffle_on" else "false"})
                return Result(True, "Shuffle on." if a == "shuffle_on" else "Shuffle off.")
            it = sp.current()
            if not it:
                return Result(False, "Nothing is playing on Spotify.")
            if a in ("like", "unlike"):
                sp.api("PUT" if a == "like" else "DELETE", "/me/tracks", query={"ids": it["id"]})
                return Result(True, f"Added {it['name']} to your Liked Songs." if a == "like" else "Removed from Liked Songs.")
            if a == "add_to_playlist":
                from polaris.core.text import fold
                pls = sp.api("GET", "/me/playlists", query={"limit": 50}).get("items", [])
                hit = next((p for p in pls if fold(arg) in fold(p["name"])), None)
                if not hit:
                    return Result(False, f"I couldn't find a playlist called {arg}.")
                sp.api("POST", f"/playlists/{hit['id']}/tracks", {"uris": [it["uri"]]})
                return Result(True, f"Added {it['name']} to {hit['name']}.")
        except Exception as e:
            return Result(False, f"Spotify said: {str(e)[:80]}")
        return Result(False, "I don't know that Spotify command.")
