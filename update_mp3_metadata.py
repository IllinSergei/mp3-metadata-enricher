from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
from dataclasses import dataclass, asdict
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import requests
from mutagen.id3 import APIC, ID3, ID3NoHeaderError, TALB, TCOM, TCON, TDRC, TIT2, TPE1, TPE2, TPOS, TPUB, TRCK, TSRC


USER_AGENT = "CodexMp3Tagger/1.0 (local metadata enrichment)"
ITUNES_COUNTRIES = ("us", "ua", "gb", "fr", "de", "it", "es", "ru")
REPORT_PATH = Path(".metadata_report.json")
CACHE_PATH = Path(".metadata_cache.json")
PLACEHOLDER_SCRIPT = Path(__file__).with_name("generate_placeholder_cover.ps1")
TEMP_DIR = Path(".cover_tmp")

MB_LAST_REQUEST = 0.0


PLACEHOLDER_ALBUMS = {
    "",
    "unknown album",
    "unsorted",
    "no title",
    "zaycev.net",
    "zaycev net",
    "sefon.me",
    "sefon me",
    "vk music",
    "vkontakte",
    "soundtrack",
}


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def format_seconds(value: float) -> str:
    seconds = max(0, int(value))
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{sec:02d}"
    return f"{minutes:02d}:{sec:02d}"


def print_progress(index: int, total: int, path: Path, result: dict[str, Any], started_at: float) -> None:
    if total <= 0:
        return
    elapsed = time.time() - started_at
    average = elapsed / index if index else 0.0
    remaining = (total - index) * average
    percent = (index / total) * 100.0
    print(
        f"[{index}/{total}] {percent:5.1f}% | elapsed {format_seconds(elapsed)} | "
        f"eta {format_seconds(remaining)} | {path.name} -> {result['final_name']} "
        f"({result['source']}, cover={result['cover_source']})",
        flush=True,
    )


def load_cache() -> dict[str, Any]:
    if CACHE_PATH.exists():
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    return {"itunes": {}, "musicbrainz": {}, "cover": {}}


def save_cache(cache: dict[str, Any]) -> None:
    CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def strip_accents(text: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)
    )


def normalize_compare(text: str) -> str:
    text = html.unescape(text or "")
    text = strip_accents(text).lower()
    text = text.replace("&", " and ")
    text = re.sub(r"\b(feat|ft)\.?\b", " ", text)
    text = re.sub(r"\(.*?(official|lyrics|audio|video|radio edit|explicit|remix|album version).*?\)", " ", text, flags=re.I)
    text = re.sub(r"[\[\]{}()]", " ", text)
    text = re.sub(r"[^0-9a-zа-яёіїєґ' ]+", " ", text, flags=re.I)
    return normalize_space(text)


def similarity(a: str, b: str) -> float:
    aa = normalize_compare(a)
    bb = normalize_compare(b)
    if not aa or not bb:
        return 0.0
    if aa == bb:
        return 1.0
    return SequenceMatcher(None, aa, bb).ratio()


def safe_filename_component(text: str) -> str:
    # Keep filenames consistent across systems by normalizing curly apostrophes.
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")
    text = normalize_space(text)
    text = re.sub(r'[\\/:*?"<>|]', "", text)
    text = text.rstrip(". ")
    return text or "Unknown"


def clean_noise(text: str) -> str:
    text = html.unescape(text or "")
    text = text.replace("_", " ")
    text = text.replace("–", "-").replace("—", "-")
    # Drop common site/source marks often embedded in pirated or reuploaded tags.
    text = re.sub(
        r"[\[(]\s*[^\])]*(?:zaycev|sefon|muzofon|mp3party|zvukoff|vkontakte|vk\.?com)[^\])]*[\])]",
        " ",
        text,
        flags=re.I,
    )
    text = re.sub(
        r"\b(?:zaycev|sefon|muzofon|mp3party|zvukoff|vkontakte|vk)\s*[._-]*\s*(?:com|net|org|ru|me|fm)\b",
        " ",
        text,
        flags=re.I,
    )
    text = re.sub(r"\b(?:zaycev|sefon|muzofon|mp3party|zvukoff|vkontakte|vk\.?com)\b", " ", text, flags=re.I)
    text = re.sub(r"\b[a-z0-9._-]+\.(?:com|net|org|ru|me|fm)\b", " ", text, flags=re.I)
    text = re.sub(r"\.(?:com|net|org|ru|me|fm)\b", " ", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\bmp3\b", " ", text, flags=re.I)
    text = re.sub(r"\s+\(1\)$", "", text)
    text = re.sub(r"(?<!\bpart)(?<!\bpt)(?<!\bvol)(?<!\bno)\s+1$", "", text, flags=re.I)
    text = normalize_space(text)
    return text


def primary_artist_name(text: str) -> str:
    text = clean_noise(text)
    text = re.split(r"\s+(feat\.?|ft\.?|with)\s+", text, flags=re.I)[0]
    text = re.split(r"\s*[,&/]\s*", text)[0]
    text = re.sub(r"[.\u00b7]", " ", text)
    return normalize_space(text)


def simplify_title_for_search(text: str) -> str:
    text = clean_noise(text)
    text = re.sub(r"\((feat\.?|ft\.?).*?\)", "", text, flags=re.I)
    text = re.sub(r"\[.*?\]", "", text)
    return normalize_space(text)


def candidate_queries(candidate: dict[str, str]) -> list[str]:
    artist = clean_noise(candidate.get("artist", ""))
    title = clean_noise(candidate.get("title", ""))
    album = clean_noise(candidate.get("album", ""))
    variants = []
    artist_variants = [
        artist,
        primary_artist_name(artist),
        normalize_space(artist.replace("'", "")),
        normalize_space(artist.replace("'", " ")),
    ]
    title_variants = [
        title,
        simplify_title_for_search(title),
        normalize_space(title.replace("'", "")),
    ]
    for art in artist_variants:
        for tit in title_variants:
            parts = [part for part in (art, tit) if part]
            if parts:
                variants.append(normalize_space(" ".join(parts)))
            if album and parts:
                variants.append(normalize_space(" ".join(parts + [album])))
    if artist and title:
        variants.append(f'artist:"{artist}" track:"{title}"')
    seen = []
    for item in variants:
        if item and item not in seen:
            seen.append(item)
    return seen


def is_placeholder_album(text: str) -> bool:
    if not text:
        return True
    normalized_placeholders = {normalize_compare(item) for item in PLACEHOLDER_ALBUMS}
    normalized = normalize_compare(text)
    if normalized in normalized_placeholders:
        return True
    # Catch low-information leftovers like ".net", "net", "com".
    return normalized in {"net", "com", "org", "ru", "me", "fm"}


def parse_filename(path: Path) -> tuple[str, str]:
    stem = path.stem
    parts = re.split(r"\s+[-–—]\s+", stem, maxsplit=1)
    if len(parts) == 2:
        return clean_noise(parts[0]), clean_noise(parts[1])
    return "", clean_noise(stem)


def first_text(tags: ID3, key: str) -> str:
    frames = tags.getall(key)
    if not frames:
        return ""
    frame = frames[0]
    value = getattr(frame, "text", [])
    if isinstance(value, list):
        return normalize_space(" / ".join(str(v) for v in value if v))
    return normalize_space(str(value))


def current_metadata(path: Path) -> dict[str, str]:
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        return {}
    data = {
        "artist": first_text(tags, "TPE1"),
        "title": first_text(tags, "TIT2"),
        "album": first_text(tags, "TALB"),
        "album_artist": first_text(tags, "TPE2"),
        "date": first_text(tags, "TDRC"),
        "genre": first_text(tags, "TCON"),
        "composer": first_text(tags, "TCOM"),
        "track": first_text(tags, "TRCK"),
        "disc": first_text(tags, "TPOS"),
        "publisher": first_text(tags, "TPUB"),
        "isrc": first_text(tags, "TSRC"),
    }
    return data


def choose_candidate(path: Path) -> dict[str, str]:
    tags = current_metadata(path)
    file_artist, file_title = parse_filename(path)
    artist = clean_noise(tags.get("artist") or "")
    title = clean_noise(tags.get("title") or "")
    album = clean_noise(tags.get("album") or "")

    if title and artist and normalize_compare(title).startswith(normalize_compare(artist) + " "):
        title = clean_noise(re.sub(rf"^{re.escape(artist)}\s*[-–—]\s*", "", title, flags=re.I))

    if not artist:
        artist = file_artist
    if not title or similarity(title, path.stem) > 0.94:
        title = file_title
    if file_artist and file_title:
        if similarity(artist, file_artist) < 0.55:
            artist = file_artist
        if similarity(title, file_title) < 0.7:
            title = file_title
    if is_placeholder_album(album):
        album = ""

    return {
        "artist": clean_noise(artist),
        "title": clean_noise(title),
        "album": clean_noise(album),
    }


def choose_candidate_from_current_tags(path: Path) -> dict[str, str]:
    tags = current_metadata(path)
    artist = clean_noise(tags.get("artist") or "")
    title = clean_noise(tags.get("title") or "")
    album = clean_noise(tags.get("album") or "")
    if is_placeholder_album(album):
        album = ""
    if not artist or not title:
        return choose_candidate(path)
    return {
        "artist": artist,
        "title": title,
        "album": album,
    }


def request_json(url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None, timeout: int = 25) -> Any:
    response = requests.get(
        url,
        params=params,
        headers={"User-Agent": USER_AGENT, **(headers or {})},
        timeout=timeout,
    )
    response.raise_for_status()
    return response.json()


def request_bytes(url: str, *, headers: dict[str, str] | None = None, timeout: int = 40) -> bytes:
    response = requests.get(url, headers={"User-Agent": USER_AGENT, **(headers or {})}, timeout=timeout)
    response.raise_for_status()
    return response.content


def score_itunes_result(candidate: dict[str, str], item: dict[str, Any]) -> tuple[float, float, float]:
    candidate_title_norm = normalize_compare(candidate["title"])
    result_title = item.get("trackName", "")
    result_title_norm = normalize_compare(result_title)
    artist_score = max(
        similarity(candidate["artist"], item.get("artistName", "")),
        similarity(candidate["artist"], item.get("collectionArtistName", "")),
    )
    title_score = similarity(candidate["title"], result_title)
    album_score = similarity(candidate["album"], item.get("collectionName", "")) if candidate["album"] else 0.0
    bonus = 0.0
    if candidate_title_norm == result_title_norm:
        bonus += 0.08
    if candidate["artist"] and normalize_compare(candidate["artist"]) in normalize_compare(item.get("artistName", "")):
        bonus += 0.05
    penalty = 0.0
    for variant in ("live", "remix", "acoustic", "instrumental", "karaoke", "edit", "version", "mix"):
        if variant in result_title_norm and variant not in candidate_title_norm:
            penalty += 0.08
    total = title_score * 0.62 + artist_score * 0.33 + album_score * 0.05 + bonus - penalty
    return total, title_score, artist_score


def itunes_lookup(candidate: dict[str, str], cache: dict[str, Any], refresh: bool = False) -> dict[str, Any] | None:
    cache_key = json.dumps(candidate, ensure_ascii=False, sort_keys=True)
    if not refresh and cache_key in cache["itunes"]:
        return cache["itunes"][cache_key]

    best: dict[str, Any] | None = None
    best_score = 0.0
    term = normalize_space(" ".join(part for part in (candidate["artist"], candidate["title"]) if part))
    queries = candidate_queries(candidate)
    if not queries:
        cache["itunes"][cache_key] = None
        return None

    for query in queries:
        for country in ITUNES_COUNTRIES:
            try:
                payload = request_json(
                    "https://itunes.apple.com/search",
                    params={"term": query, "entity": "song", "limit": 12, "country": country},
                )
            except Exception:
                continue
            for item in payload.get("results", []):
                score, title_score, artist_score = score_itunes_result(candidate, item)
                if candidate["artist"] and artist_score < 0.34:
                    continue
                if candidate["title"] and title_score < 0.72:
                    continue
                if has_unwanted_variant(candidate, {"title": item.get("trackName", ""), "album": item.get("collectionName", "")}):
                    continue
                if score > best_score:
                    best_score = score
                    best = {"score": round(score, 4), "country": country, "item": item}
            if best_score >= 0.9:
                break
        if best_score >= 0.9:
            break

    accepted = best if best and best_score >= 0.72 else None
    cache["itunes"][cache_key] = accepted
    return accepted


def musicbrainz_wait() -> None:
    global MB_LAST_REQUEST
    wait_for = 1.05 - (time.time() - MB_LAST_REQUEST)
    if wait_for > 0:
        time.sleep(wait_for)
    MB_LAST_REQUEST = time.time()


def score_mb_result(candidate: dict[str, str], rec: dict[str, Any]) -> float:
    artist_credit = " ".join(ac.get("name", "") for ac in rec.get("artist-credit", []))
    title_score = similarity(candidate["title"], rec.get("title", ""))
    artist_score = similarity(candidate["artist"], artist_credit)
    mb_score = float(rec.get("score", 0.0)) / 100.0
    return title_score * 0.5 + artist_score * 0.2 + mb_score * 0.3


def choose_mb_release(candidate: dict[str, str], releases: list[dict[str, Any]]) -> dict[str, Any]:
    if not releases:
        return {}
    candidate_album = normalize_compare(candidate.get("album", ""))
    candidate_title = normalize_compare(candidate.get("title", ""))
    best_release = releases[0]
    best_score = -9.0
    for release in releases:
        title_norm = normalize_compare(release.get("title", ""))
        score = 0.0
        if candidate_album:
            score += similarity(candidate["album"], release.get("title", "")) * 0.4
        if release.get("status") == "Official":
            score += 0.08
        for variant in ("live", "remix", "acoustic", "instrumental", "karaoke", "edit", "version", "mix"):
            if variant in title_norm and variant not in candidate_album and variant not in candidate_title:
                score -= 0.35
        if title_norm == candidate_title:
            score += 0.12
        date = release.get("date", "")
        if date:
            score += 0.02
        if score > best_score:
            best_score = score
            best_release = release
    return best_release


def has_unwanted_variant(candidate: dict[str, str], metadata: dict[str, Any]) -> bool:
    candidate_blob = normalize_compare(" ".join([candidate.get("artist", ""), candidate.get("title", ""), candidate.get("album", "")]))
    metadata_blob = normalize_compare(" ".join([metadata.get("title", ""), metadata.get("album", "")]))
    for variant in ("live", "remix", "acoustic", "instrumental", "karaoke", "edit", "version", "mix"):
        if variant in metadata_blob and variant not in candidate_blob:
            return True
    return False


def musicbrainz_search(candidate: dict[str, str], cache: dict[str, Any], refresh: bool = False) -> dict[str, Any] | None:
    cache_key = json.dumps(candidate, ensure_ascii=False, sort_keys=True)
    if not refresh and cache_key in cache["musicbrainz"]:
        return cache["musicbrainz"][cache_key]

    query_parts = []
    if candidate["artist"]:
        query_parts.append(f'artist:"{candidate["artist"]}"')
    if candidate["title"]:
        query_parts.append(f'recording:"{candidate["title"]}"')
    if candidate["album"]:
        query_parts.append(f'release:"{candidate["album"]}"')
    if not query_parts:
        cache["musicbrainz"][cache_key] = None
        return None

    try:
        musicbrainz_wait()
        payload = request_json(
            "https://musicbrainz.org/ws/2/recording/",
            params={"query": " AND ".join(query_parts), "fmt": "json", "limit": 8},
        )
    except Exception:
        cache["musicbrainz"][cache_key] = None
        return None

    recordings = payload.get("recordings", [])
    best = None
    best_score = 0.0
    for rec in recordings:
        score = score_mb_result(candidate, rec)
        if score > best_score:
            best_score = score
            best = rec

    if not best or best_score < 0.68:
        cache["musicbrainz"][cache_key] = None
        return None

    release = choose_mb_release(candidate, best.get("releases") or [])
    release_id = release.get("id")
    release_detail = None
    recording_detail = None

    if release_id:
        try:
            musicbrainz_wait()
            release_detail = request_json(
                f"https://musicbrainz.org/ws/2/release/{release_id}",
                params={"fmt": "json", "inc": "recordings+artist-credits+labels+genres"},
            )
        except Exception:
            release_detail = None

    try:
        musicbrainz_wait()
        recording_detail = request_json(
            f"https://musicbrainz.org/ws/2/recording/{best['id']}",
            params={"fmt": "json", "inc": "artist-credits+genres+isrcs+work-rels"},
        )
    except Exception:
        recording_detail = None

    result = {
        "score": round(best_score, 4),
        "recording": best,
        "release": release_detail,
        "recording_detail": recording_detail,
    }
    cache["musicbrainz"][cache_key] = result
    return result


def score_deezer_result(candidate: dict[str, str], item: dict[str, Any]) -> float:
    artist_name = item.get("artist", {}).get("name", "")
    album_name = item.get("album", {}).get("title", "")
    title_name = item.get("title", "")
    artist_score = max(similarity(candidate["artist"], artist_name), similarity(primary_artist_name(candidate["artist"]), artist_name))
    title_score = max(similarity(candidate["title"], title_name), similarity(simplify_title_for_search(candidate["title"]), title_name))
    album_score = similarity(candidate["album"], album_name) if candidate.get("album") else 0.0
    penalty = 0.0
    if has_unwanted_variant(candidate, {"title": title_name, "album": album_name}):
        penalty += 0.3
    return title_score * 0.6 + artist_score * 0.3 + album_score * 0.1 - penalty


def deezer_lookup(candidate: dict[str, str], cache: dict[str, Any], refresh: bool = False) -> dict[str, Any] | None:
    cache_key = json.dumps(candidate, ensure_ascii=False, sort_keys=True)
    cache.setdefault("deezer", {})
    if not refresh and cache_key in cache["deezer"]:
        return cache["deezer"][cache_key]

    best = None
    best_score = 0.0
    artist = candidate.get("artist", "")
    title = candidate.get("title", "")
    deezer_queries = candidate_queries(candidate)
    if artist and title:
        deezer_queries.extend(
            [
                f'artist:"{primary_artist_name(artist)}" track:"{simplify_title_for_search(title)}"',
                normalize_space(f"{primary_artist_name(artist)} {simplify_title_for_search(title)}"),
            ]
        )

    seen_queries: set[str] = set()
    for query in deezer_queries:
        if query in seen_queries:
            continue
        seen_queries.add(query)
        try:
            payload = request_json("https://api.deezer.com/search", params={"q": query})
        except Exception:
            continue
        for item in payload.get("data", []):
            score = score_deezer_result(candidate, item)
            if score > best_score:
                best_score = score
                best = {"score": round(score, 4), "item": item}
        if best_score >= 0.88:
            break

    accepted = best if best and best_score >= 0.66 else None
    cache["deezer"][cache_key] = accepted
    return accepted


def parse_mb_metadata(result: dict[str, Any]) -> dict[str, Any]:
    rec = result["recording"]
    release = result.get("release") or {}
    recording_detail = result.get("recording_detail") or {}
    artist = " ".join(ac.get("name", "") for ac in rec.get("artist-credit", []))
    title = rec.get("title", "")
    album = release.get("title") or ((rec.get("releases") or [{}])[0].get("title", ""))
    album_artist = " ".join(ac.get("name", "") for ac in (release.get("artist-credit") or rec.get("artist-credit", [])))
    date = release.get("date") or ((rec.get("releases") or [{}])[0].get("date", ""))

    track_value = ""
    disc_value = ""
    if release.get("media"):
        for medium in release["media"]:
            for index, track in enumerate(medium.get("tracks", []), start=1):
                if track.get("recording", {}).get("id") == rec.get("id"):
                    track_count = medium.get("track-count") or len(medium.get("tracks", []))
                    track_value = f"{index}/{track_count}" if track_count else str(index)
                    disc_number = medium.get("position")
                    disc_count = len(release["media"])
                    if disc_number:
                        disc_value = f"{disc_number}/{disc_count}" if disc_count else str(disc_number)
                    break
            if track_value:
                break

    composers = []
    for rel in recording_detail.get("relations", []):
        if rel.get("type") in {"composer", "writer", "lyricist"} and rel.get("artist", {}).get("name"):
            composers.append(rel["artist"]["name"])
    composers = list(dict.fromkeys(composers))

    genre = ""
    genres = recording_detail.get("genres") or release.get("genres") or []
    if genres:
        genre = genres[0].get("name", "")
    elif recording_detail.get("tags"):
        genre = recording_detail["tags"][0].get("name", "")

    publisher = ""
    labels = release.get("label-info") or []
    for item in labels:
        label = item.get("label") or {}
        label_name = label.get("name")
        if label_name:
            publisher = label_name
            break

    isrc = ""
    isrcs = recording_detail.get("isrcs") or []
    if isrcs:
        isrc = isrcs[0]

    return {
        "artist": clean_noise(artist),
        "title": clean_noise(title),
        "album": clean_noise(album),
        "album_artist": clean_noise(album_artist),
        "date": clean_noise(date),
        "track": track_value,
        "disc": disc_value,
        "genre": clean_noise(genre),
        "composer": clean_noise(" / ".join(composers)),
        "publisher": clean_noise(publisher),
        "isrc": clean_noise(isrc),
        "cover_url": f"https://coverartarchive.org/release/{release['id']}/front-1200" if release.get("id") else "",
    }


def parse_itunes_metadata(result: dict[str, Any]) -> dict[str, Any]:
    item = result["item"]
    artwork = item.get("artworkUrl100", "")
    artwork = re.sub(r"/[0-9]+x[0-9]+bb\.", "/1200x1200bb.", artwork)
    track_value = ""
    if item.get("trackNumber"):
        track_value = str(item["trackNumber"])
        if item.get("trackCount"):
            track_value = f"{item['trackNumber']}/{item['trackCount']}"
    disc_value = ""
    if item.get("discNumber"):
        disc_value = str(item["discNumber"])
        if item.get("discCount"):
            disc_value = f"{item['discNumber']}/{item['discCount']}"
    return {
        "artist": clean_noise(item.get("artistName", "")),
        "title": clean_noise(item.get("trackName", "")),
        "album": clean_noise(item.get("collectionName", "")),
        "album_artist": clean_noise(item.get("collectionArtistName") or item.get("artistName", "")),
        "date": clean_noise((item.get("releaseDate") or "")[:10]),
        "track": track_value,
        "disc": disc_value,
        "genre": clean_noise(item.get("primaryGenreName", "")),
        "composer": "",
        "publisher": clean_noise(item.get("copyright", "")),
        "isrc": "",
        "cover_url": artwork,
    }


def parse_deezer_metadata(result: dict[str, Any]) -> dict[str, Any]:
    item = result["item"]
    album = item.get("album", {}) or {}
    artist = item.get("artist", {}) or {}
    date = clean_noise((item.get("release_date") or "")[:10])
    return {
        "artist": clean_noise(artist.get("name", "")),
        "title": clean_noise(item.get("title", "")),
        "album": clean_noise(album.get("title", "")),
        "album_artist": clean_noise(artist.get("name", "")),
        "date": date,
        "track": str(item.get("track_position") or ""),
        "disc": str(item.get("disk_number") or ""),
        "genre": "",
        "composer": "",
        "publisher": "",
        "isrc": "",
        "cover_url": album.get("cover_xl") or album.get("cover_big") or album.get("cover_medium") or "",
    }


def choose_metadata(candidate: dict[str, str], cache: dict[str, Any], refresh: bool = False) -> tuple[dict[str, Any], str, float]:
    itunes = itunes_lookup(candidate, cache, refresh=refresh)
    mb = musicbrainz_search(candidate, cache, refresh=refresh)
    deezer = deezer_lookup(candidate, cache, refresh=refresh)
    if itunes:
        metadata = parse_itunes_metadata(itunes)
        if mb:
            mb_metadata = parse_mb_metadata(mb)
            if has_unwanted_variant(candidate, mb_metadata):
                mb_metadata = {}
            for key in ("composer", "publisher", "isrc", "genre", "track", "disc"):
                if not metadata.get(key) and mb_metadata.get(key):
                    metadata[key] = mb_metadata[key]
            if not metadata.get("cover_url") and mb_metadata.get("cover_url"):
                metadata["cover_url"] = mb_metadata["cover_url"]
            if mb_metadata and itunes["score"] < 0.78 and mb["score"] >= itunes["score"] + 0.12:
                return mb_metadata, "musicbrainz", float(mb["score"])
        if deezer:
            deezer_metadata = parse_deezer_metadata(deezer)
            if not metadata.get("cover_url") and deezer_metadata.get("cover_url"):
                metadata["cover_url"] = deezer_metadata["cover_url"]
            for key in ("genre", "track", "disc", "date", "album"):
                if not metadata.get(key) and deezer_metadata.get(key):
                    metadata[key] = deezer_metadata[key]
        return metadata, "itunes", float(itunes["score"])
    if mb:
        mb_metadata = parse_mb_metadata(mb)
        if not has_unwanted_variant(candidate, mb_metadata):
            return mb_metadata, "musicbrainz", float(mb["score"])
    if deezer:
        return parse_deezer_metadata(deezer), "deezer", float(deezer["score"])
    return candidate | {
        "album_artist": candidate.get("artist", ""),
        "date": "",
        "track": "",
        "disc": "",
        "genre": "",
        "composer": "",
        "publisher": "",
        "isrc": "",
        "cover_url": "",
    }, "filename", 0.0


def image_mime_from_bytes(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return "image/jpeg"


def cover_cache_key(url: str) -> str:
    return str(abs(hash(url)))


def generate_placeholder_cover(path: Path, artist: str, title: str) -> bytes | None:
    TEMP_DIR.mkdir(exist_ok=True)
    cover_path = TEMP_DIR / f"{safe_filename_component(artist)} - {safe_filename_component(title)}.jpg"
    command = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(PLACEHOLDER_SCRIPT),
        "-Artist",
        artist,
        "-Title",
        title,
        "-OutFile",
        str(cover_path),
    ]
    try:
        subprocess.run(command, check=True, capture_output=True, text=True)
    except Exception:
        return None
    if cover_path.exists():
        return cover_path.read_bytes()
    return None


def get_cover_bytes(metadata: dict[str, Any], cache: dict[str, Any], path: Path) -> tuple[bytes | None, str]:
    url = metadata.get("cover_url", "")
    if url:
        key = cover_cache_key(url)
        cache_entry = cache["cover"].get(key)
        if cache_entry:
            try:
                return Path(cache_entry).read_bytes(), "download-cache"
            except Exception:
                pass
        try:
            data = request_bytes(url)
            TEMP_DIR.mkdir(exist_ok=True)
            ext = ".jpg" if image_mime_from_bytes(data) == "image/jpeg" else ".png"
            local_path = TEMP_DIR / f"{key}{ext}"
            local_path.write_bytes(data)
            cache["cover"][key] = str(local_path)
            return data, "download"
        except Exception:
            pass

    data = generate_placeholder_cover(path, metadata.get("artist", ""), metadata.get("title", ""))
    if data:
        return data, "placeholder"
    return None, "missing"


def set_text_frame(tags: ID3, frame_id: str, frame_cls: Any, value: str) -> None:
    tags.delall(frame_id)
    value = normalize_space(value)
    if value:
        # ID3v2.3 + UTF-16 is broadly compatible with Windows Media Player.
        tags.add(frame_cls(encoding=1, text=value))


def write_tags(path: Path, metadata: dict[str, Any], cover_bytes: bytes | None) -> None:
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()

    set_text_frame(tags, "TIT2", TIT2, metadata.get("title", ""))
    set_text_frame(tags, "TPE1", TPE1, metadata.get("artist", ""))
    set_text_frame(tags, "TALB", TALB, metadata.get("album", ""))
    set_text_frame(tags, "TPE2", TPE2, metadata.get("album_artist", metadata.get("artist", "")))
    set_text_frame(tags, "TDRC", TDRC, metadata.get("date", ""))
    set_text_frame(tags, "TRCK", TRCK, metadata.get("track", ""))
    set_text_frame(tags, "TPOS", TPOS, metadata.get("disc", ""))
    set_text_frame(tags, "TCON", TCON, metadata.get("genre", ""))
    set_text_frame(tags, "TCOM", TCOM, metadata.get("composer", ""))
    set_text_frame(tags, "TPUB", TPUB, metadata.get("publisher", ""))
    set_text_frame(tags, "TSRC", TSRC, metadata.get("isrc", ""))

    tags.delall("APIC")
    if cover_bytes:
        tags.add(
            APIC(
                encoding=1,
                mime=image_mime_from_bytes(cover_bytes),
                type=3,
                desc="Cover",
                data=cover_bytes,
            )
        )

    tags.save(path, v2_version=3)


def rename_file(path: Path, metadata: dict[str, Any]) -> Path:
    artist = safe_filename_component(metadata.get("artist", "") or "Unknown Artist")
    title = safe_filename_component(metadata.get("title", "") or path.stem)
    target = path.with_name(f"{artist} - {title}{path.suffix}")
    if target == path:
        return path
    if target.exists():
        return path
    path.rename(target)
    return target


def process_file(path: Path, cache: dict[str, Any], apply_changes: bool, cover_only: bool = False, refresh: bool = False) -> dict[str, Any]:
    if not path.exists():
        return {
            "original_name": path.name,
            "final_name": path.name,
            "candidate": {"artist": "", "title": "", "album": ""},
            "metadata": {},
            "source": "missing",
            "confidence": 0.0,
            "cover_source": "missing",
        }
    candidate = choose_candidate_from_current_tags(path) if cover_only else choose_candidate(path)
    metadata, source, confidence = choose_metadata(candidate, cache, refresh=refresh)

    if not metadata.get("artist"):
        metadata["artist"] = candidate.get("artist") or "Unknown Artist"
    if not metadata.get("title"):
        metadata["title"] = candidate.get("title") or path.stem
    if not metadata.get("album_artist"):
        metadata["album_artist"] = metadata.get("artist", "")
    if not metadata.get("album") and candidate.get("album"):
        metadata["album"] = candidate["album"]

    cover_bytes, cover_source = get_cover_bytes(metadata, cache, path)

    final_path = path
    if apply_changes:
        if cover_only:
            try:
                tags = ID3(path)
            except ID3NoHeaderError:
                tags = ID3()
            tags.delall("APIC")
            if cover_bytes:
                tags.add(
                    APIC(
                        encoding=1,
                        mime=image_mime_from_bytes(cover_bytes),
                        type=3,
                        desc="Cover",
                        data=cover_bytes,
                    )
                )
            tags.save(path, v2_version=3)
        else:
            write_tags(path, metadata, cover_bytes)
            final_path = rename_file(path, metadata)

    return {
        "original_name": path.name,
        "final_name": final_path.name,
        "candidate": candidate,
        "metadata": metadata,
        "source": source,
        "confidence": round(confidence, 4),
        "cover_source": cover_source,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--files", nargs="*", default=[])
    parser.add_argument("--cover-only", action="store_true")
    parser.add_argument("--refresh-cache", action="store_true")
    args = parser.parse_args()

    TEMP_DIR.mkdir(exist_ok=True)
    cache = load_cache()
    if args.files:
        files = [Path(name) for name in args.files if Path(name).exists()]
    else:
        files = sorted(Path(".").glob("*.mp3"))
    if args.limit:
        files = files[: args.limit]

    report = {
        "generated_at": now_iso(),
        "apply": args.apply,
        "count": len(files),
        "results": [],
    }
    started_at = time.time()

    for index, path in enumerate(files, start=1):
        result = process_file(path, cache, args.apply, args.cover_only, args.refresh_cache)
        report["results"].append(result)
        print_progress(index, len(files), path, result, started_at)
        if index % 10 == 0:
            save_cache(cache)
            REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    save_cache(cache)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"processed": len(files), "apply": args.apply, "report": str(REPORT_PATH)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
