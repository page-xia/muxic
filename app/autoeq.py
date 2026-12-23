"""AutoEq profile index and on-demand ParametricEQ loader."""
import hashlib
import json
import math
import re
import tempfile
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote

import httpx

AUTOEQ_COMMIT = "7ae0f56d53074872b028649617a22bbb4232feb7"
AUTOEQ_REPOSITORY = "jaakkopasanen/AutoEq"
AUTOEQ_INDEX_PATH = Path(__file__).resolve().parent.parent / "data" / "autoeq_profiles.json"
_PREAMP = re.compile(r"^Preamp:\s*([-+0-9.eE]+)\s*dB$", re.I)
_FILTER = re.compile(
    r"^Filter\s+\d+:\s+(ON|OFF)\s+(PK|LSC|HSC)\s+Fc\s+([-+0-9.eE]+)\s*Hz\s+"
    r"Gain\s+([-+0-9.eE]+)\s*dB\s+Q\s+([-+0-9.eE]+)\s*$", re.I
)
_FILTER_TYPES = {"PK": "peaking", "LSC": "lowshelf", "HSC": "highshelf"}


def parse_index_markdown(text: str):
    rows = []
    seen = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line.startswith("- ["):
            continue
        link_start = line.find("](")
        link_end = line.rfind(") by ")
        if link_start < 0 or link_end <= link_start:
            continue
        name = line[3:link_start].strip()
        directory_url = line[link_start + 2:link_end]
        source = line[link_end + 5:].strip()
        if not directory_url.startswith("./"):
            continue
        directory = unquote(directory_url[2:]).strip("/")
        parts = PurePosixPath(directory).parts
        if not parts or any(part in (".", "..") for part in parts):
            raise ValueError("invalid AutoEq profile path")
        identity = f"{name}\\0{source}\\0{directory}"
        profile_id = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:16]
        if profile_id in seen:
            continue
        seen.add(profile_id)
        leaf = parts[-1]
        rows.append({
            "id": profile_id,
            "name": name,
            "source": source,
            "profile_file": f"results/{directory}/{leaf} ParametricEQ.txt",
        })
    if not rows:
        raise ValueError("AutoEq index contains no profile entries")
    return rows


def load_index(path=AUTOEQ_INDEX_PATH):
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("commit") != AUTOEQ_COMMIT or not isinstance(payload.get("profiles"), list):
        raise ValueError("unsupported AutoEq index version")
    return payload["profiles"]


def search_profiles(profiles, query: str, limit: int = 30):
    needle = (query or "").strip().casefold()
    if len(needle) < 2:
        return []
    matches = [p for p in profiles if needle in (p["name"] + " " + p["source"]).casefold()]
    matches.sort(key=lambda p: (not p["name"].casefold().startswith(needle), p["name"].casefold(), p["source"].casefold()))
    return [{"id": p["id"], "name": p["name"], "source": p["source"]} for p in matches[:max(1, min(50, int(limit)))] ]


def profile_urls(entry):
    path = quote(entry["profile_file"], safe="/")
    return [
        # jsDelivr mirrors GitHub and is reachable from mainland China hosts.
        f"https://cdn.jsdelivr.net/gh/{AUTOEQ_REPOSITORY}@{AUTOEQ_COMMIT}/{path}",
        f"https://raw.githubusercontent.com/{AUTOEQ_REPOSITORY}/{AUTOEQ_COMMIT}/{path}",
    ]


def profile_url(entry):
    return profile_urls(entry)[0]


def parse_profile_text(text: str):
    preamp_db = None
    filters = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        preamp_match = _PREAMP.match(line)
        if preamp_match:
            preamp_db = float(preamp_match.group(1))
            continue
        if not line.startswith("Filter "):
            continue
        match = _FILTER.match(line)
        if not match:
            raise ValueError("unsupported AutoEq filter syntax")
        enabled, kind, frequency, gain_db, q = match.groups()
        if enabled.upper() == "OFF":
            continue
        filt = {
            "type": _FILTER_TYPES[kind.upper()],
            "frequency": float(frequency),
            "gain_db": float(gain_db),
            "q": float(q),
        }
        if not all(math.isfinite(v) for v in (filt["frequency"], filt["gain_db"], filt["q"])):
            raise ValueError("non-finite AutoEq filter value")
        if not 10 <= filt["frequency"] <= 24000 or not -30 <= filt["gain_db"] <= 30 or not 0.1 <= filt["q"] <= 20:
            raise ValueError("AutoEq filter value outside supported bounds")
        filters.append(filt)
    if preamp_db is None or not math.isfinite(preamp_db) or not -30 <= preamp_db <= 12:
        raise ValueError("invalid AutoEq preamp")
    if not filters or len(filters) > 16:
        raise ValueError("unsupported number of AutoEq filters")
    return {"preamp_db": preamp_db, "filters": filters}


async def fetch_profile(profile_id: str, profiles, cache_dir):
    entry = next((p for p in profiles if p["id"] == profile_id), None)
    if not entry:
        raise KeyError(profile_id)
    cache_path = Path(cache_dir) / f"autoeq-profiles/{profile_id}.json"
    if cache_path.is_file():
        return json.loads(cache_path.read_text(encoding="utf-8"))
    text = None
    missing = 0
    last_error = None
    async with httpx.AsyncClient(timeout=12, follow_redirects=True) as client:
        for url in profile_urls(entry):
            try:
                response = await client.get(url, headers={"User-Agent": "music-web/1.0"})
            except httpx.HTTPError as err:
                last_error = err
                continue
            if response.status_code == 404:
                missing += 1
                continue
            response.raise_for_status()
            text = response.text
            break
    if text is None:
        if missing == len(profile_urls(entry)):
            raise FileNotFoundError(entry["profile_file"])
        raise last_error or RuntimeError("AutoEq profile download failed")
    profile = {
        **entry,
        **parse_profile_text(text),
        "commit": AUTOEQ_COMMIT,
    }
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=cache_path.parent, delete=False) as temp:
        json.dump(profile, temp, ensure_ascii=False, separators=(",", ":"))
        temp_path = Path(temp.name)
    temp_path.replace(cache_path)
    return profile
