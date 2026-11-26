"""Numbers for the stats page: application funnel, locations, and Claude token usage.

Token usage is read from Claude Code's own local transcripts (~/.claude/projects/*latex-application-workflow*),
so it is measured, not estimated. Each API response is counted once (deduplicated by request id, since
forked sessions copy earlier messages). Only usage numbers are read; message text is ignored.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import json
from pathlib import Path
import re

# City -> (lat, lon). Matched against the free-text location of each role, longest name first.
CITIES = {
    "Amsterdam": (52.3676, 4.9041), "Amstelveen": (52.3114, 4.8701), "Schiphol": (52.3080, 4.7640),
    "Hoofddorp": (52.3030, 4.6890), "Zaandam": (52.4420, 4.8292), "Haarlem": (52.3874, 4.6462),
    "Diemen": (52.3390, 4.9590), "Almere": (52.3508, 5.2647), "Hilversum": (52.2292, 5.1669),
    "Utrecht": (52.0907, 5.1214), "Nieuwegein": (52.0291, 5.0819), "Amersfoort": (52.1561, 5.3878),
    "Rotterdam": (51.9244, 4.4777), "Schiedam": (51.9192, 4.3989), "Delft": (52.0116, 4.3571),
    "Den Haag": (52.0705, 4.3007), "The Hague": (52.0705, 4.3007), "Leiden": (52.1601, 4.4970),
    "Zoetermeer": (52.0607, 4.4940), "Gouda": (52.0115, 4.7105), "Dordrecht": (51.8133, 4.6901),
    "Eindhoven": (51.4416, 5.4697), "Veldhoven": (51.4183, 5.4027), "Best": (51.5076, 5.3900),
    "Helmond": (51.4793, 5.6570), "Veghel": (51.6167, 5.5486), "Oss": (51.7650, 5.5180),
    "'s-Hertogenbosch": (51.6978, 5.3037), "Den Bosch": (51.6978, 5.3037), "Tilburg": (51.5555, 5.0913),
    "Breda": (51.5719, 4.7683), "Etten-Leur": (51.5706, 4.6356), "Roosendaal": (51.5308, 4.4653),
    "Bergen op Zoom": (51.4949, 4.2911), "Nijmegen": (51.8126, 5.8372), "Arnhem": (51.9851, 5.8987),
    "Wageningen": (51.9692, 5.6654), "Ede": (52.0402, 5.6649), "Apeldoorn": (52.2112, 5.9699),
    "Deventer": (52.2661, 6.1552), "Zwolle": (52.5168, 6.0830), "Nunspeet": (52.3780, 5.7850),
    "Lelystad": (52.5185, 5.4714), "Enschede": (52.2215, 6.8937), "Groningen": (53.2194, 6.5665),
    "Leeuwarden": (53.2012, 5.7999), "Alkmaar": (52.6324, 4.7534), "Maastricht": (50.8514, 5.6910),
    "Heerlen": (50.8882, 5.9795), "Kerkrade": (50.8660, 6.0700), "Venlo": (51.3704, 6.1724),
}
_CITY_RE = [(c, re.compile(rf"(?<![\w-]){re.escape(c)}(?!\w)", re.I)) for c in sorted(CITIES, key=len, reverse=True)]

INTERVIEW = {"Interview", "Round 1", "Round 2", "Final Round", "Follow-up Docs"}


def city_of(location: str) -> str | None:
    for city, pattern in _CITY_RE:
        if pattern.search(location or ""):
            return "Den Haag" if city == "The Hague" else "'s-Hertogenbosch" if city == "Den Bosch" else city
    return None


def applications(targets: list[dict]) -> dict:
    roles = [t for t in targets if t["id"] != "000"]
    progress = Counter(t["progress"] for t in roles)
    applied = [t for t in roles if t["group"] >= 1]
    interviewed = [t for t in roles if t["progress"] in INTERVIEW or t["progress"] == "Offer"]
    places: dict[str, dict] = {}
    unplaced = []
    for t in roles:
        city = city_of(t["location"] or "")
        if not city:
            unplaced.append({"company": t["company"], "location": t["location"] or "—"})
            continue
        p = places.setdefault(city, {"city": city, "lat": CITIES[city][0], "lon": CITIES[city][1],
                                     "total": 0, "interview": 0, "roles": []})
        p["total"] += 1
        p["interview"] += t in interviewed
        p["roles"].append({"id": t["id"], "company": t["company"], "role": t["role"], "progress": t["progress"]})
    per_day = Counter(t["date_applied"] for t in applied if t["date_applied"])
    return {
        "total": len(roles),
        "applied": len(applied),
        "interview": len(interviewed),
        "offer": progress.get("Offer", 0),
        "rejected": progress.get("Rejected", 0),
        "waiting": progress.get("Applied", 0),
        "preparing": sum(1 for t in roles if t["group"] == 0),
        "progress": progress.most_common(),
        "applied_per_day": sorted(per_day.items()),
        "places": sorted(places.values(), key=lambda p: -p["total"]),
        "unplaced": unplaced,
    }


# ---- token usage from Claude Code transcripts ----

_FILE_CACHE: dict[Path, tuple[tuple[float, int], dict]] = {}
TOKEN_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


def _scan(path: Path) -> dict:
    """request id -> (day, source, model, usage) for one transcript, cached by mtime and size."""
    stat = path.stat()
    key = (stat.st_mtime, stat.st_size)
    cached = _FILE_CACHE.get(path)
    if cached and cached[0] == key:
        return cached[1]
    found = {}
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if '"usage"' not in line or '"assistant"' not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            msg = d.get("message") or {}
            usage = msg.get("usage")
            if d.get("type") != "assistant" or not isinstance(usage, dict):
                continue
            rid = d.get("requestId") or msg.get("id") or f"{path.name}:{len(found)}"
            source = "webui" if d.get("entrypoint") == "sdk-cli" else "chat"
            found[rid] = ((d.get("timestamp") or "")[:10], source, msg.get("model") or "?",
                          tuple(int(usage.get(k) or 0) for k in TOKEN_KEYS))
    _FILE_CACHE[path] = (key, found)
    return found


def tokens(home: Path = Path.home(), repo_name: str = "latex-application-workflow") -> dict:
    requests: dict[str, tuple] = {}
    sessions = Counter()
    projects = home / ".claude/projects"
    for folder in projects.glob(f"*{repo_name}*") if projects.is_dir() else []:
        for path in folder.glob("*.jsonl"):
            try:
                found = _scan(path)
            except OSError:
                continue
            requests.update(found)
            if found:
                sessions[next(iter(found.values()))[1]] += 1
    total = dict.fromkeys(TOKEN_KEYS, 0)
    by_source = {s: dict.fromkeys(TOKEN_KEYS, 0) for s in ("webui", "chat")}
    by_day: dict[str, dict] = defaultdict(lambda: {"webui": 0, "chat": 0})
    by_model = Counter()
    for day, source, model, usage in requests.values():
        for k, v in zip(TOKEN_KEYS, usage):
            total[k] += v
            by_source[source][k] += v
        by_day[day][source] += sum(usage)
        by_model[model] += sum(usage)
    return {
        "total": total, "by_source": by_source, "sessions": dict(sessions), "requests": len(requests),
        "by_day": [{"day": d, **v} for d, v in sorted(by_day.items()) if d],
        "by_model": by_model.most_common(),
    }
