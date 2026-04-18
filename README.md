# MP3 Metadata Enricher

A small utility to clean MP3 tags, fetch better metadata from online sources, and embed album covers.

## Files

- `update_mp3_metadata.py` - main script
- `generate_placeholder_cover.ps1` - generates a fallback cover image when no online cover is found

## What it does

- Reads existing ID3 tags and filename hints (`Artist - Title.mp3`)
- Removes common garbage in tags (for example site names)
- Searches metadata using:
  - iTunes
  - MusicBrainz
  - Deezer
- Chooses the best match with a scoring strategy
- Writes cleaned ID3 tags (saved as ID3v2.3 for better Windows Media Player compatibility)
- Embeds front cover art (downloaded or generated placeholder)
- Renames file to `Artist - Title.mp3` when possible
- Writes a run report to `.metadata_report.json`
- Uses cache in `.metadata_cache.json` to reduce repeated requests

## Requirements

- Python 3.10+
- Windows PowerShell (for placeholder cover generation)

Install Python packages:

```powershell
pip install requests mutagen
```

## Usage

Open PowerShell in the folder with MP3 files.

### 1) Dry run (no file changes)

```powershell
python -X utf8 .\update_mp3_metadata.py
```

### 2) Apply changes to all MP3 files in current folder

```powershell
python -X utf8 .\update_mp3_metadata.py --apply
```

### 3) Apply changes only to selected files

```powershell
python -X utf8 .\update_mp3_metadata.py --apply --files "5'nizza - Vesna.mp3" "Artist - Track.mp3"
```

### 4) Refresh online lookups (ignore metadata cache)

```powershell
python -X utf8 .\update_mp3_metadata.py --apply --refresh-cache
```

### 5) Update only covers

```powershell
python -X utf8 .\update_mp3_metadata.py --apply --cover-only
```

### 6) Limit number of processed files

```powershell
python -X utf8 .\update_mp3_metadata.py --apply --limit 10
```

## Output

- Progress is printed for each file with percentage and ETA
- Final summary is printed as JSON
- Detailed per-file result is saved to `.metadata_report.json`

## Notes

- Online metadata quality depends on source availability and exact track naming.
- Some tracks may still fall back to filename-based metadata.
- If a file is locked by another app, rename/write can fail until the file is released.
