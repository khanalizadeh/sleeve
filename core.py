from __future__ import annotations

import filecmp
import hashlib
import os
import re
import shutil
import stat
import tempfile
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import mutagen
from mutagen.id3 import ID3, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TPOS, TRCK

EXTENSIONS = {'.mp3', '.flac', '.m4a', '.mp4', '.ogg', '.opus', '.wav', '.aif', '.aiff'}
FIELDS = ('title', 'artist', 'album', 'albumartist', 'tracknumber', 'discnumber', 'date', 'genre')
FRAMES = dict(zip(FIELDS, (TIT2, TPE1, TALB, TPE2, TRCK, TPOS, TDRC, TCON)))
TOTAL_TAGS = {
    'tracknumber': ('tracktotal', 'totaltracks'),
    'discnumber': ('disctotal', 'totaldiscs'),
}
DISC_FOLDER = re.compile(r'(?:cd|disc|disk)[ _.-]*(\d+)', re.I)
FILE_NUMBER = re.compile(r'^([0-9]{1,3})(?:\s*[-.]\s*|\s+)(?=\S)')
BRACKETS = re.compile(r'\(([^()]*)\)|\[([^\[\]]*)\]')
SEPARATOR = re.compile(r'\s+[-–—]\s+|:\s+')
RELEASE_MARKER = re.compile(
    r'\b(?:deluxe|expanded|special|collector|limited|anniversary|bonus|'
    r'remaster(?:ed|ing)?|reissue|edition)\b'
)
RELEASE_WORDS = re.compile(
    r'\b(?:super|deluxe|expanded|extended|special|collector|collectors|s|limited|'
    r'anniversary|bonus|remaster(?:ed|ing)?|reissue|edition|version|release|'
    r'digital(?:ly)?|album|original|standard|studio|tracks?|disc|cd|stereo|mono|'
    r'\d+(?:st|nd|rd|th)?|year|years|in|en|de|du)\b'
)


def text(value: str) -> str:
    return ' '.join(unicodedata.normalize('NFC', value).split())


def key(value: str) -> str:
    return text(value).casefold()


def is_release_label(value: str, *, album: bool) -> bool:
    folded = ''.join(c for c in unicodedata.normalize('NFKD', key(value)) if not unicodedata.combining(c))
    folded = re.sub(r'remasteris(?:e|ee|ation)', 'remastered', folded)
    folded = folded.replace('re-issue', 'reissue').replace('re-release', 'reissue')
    if re.fullmatch(r'(?:original |standard |studio )?album (?:version|mix)|(?:original|standard|studio) version', folded):
        return True
    if album and folded == 'extended':
        return True
    return bool(RELEASE_MARKER.search(folded)) and not re.search(r'\w', RELEASE_WORDS.sub('', folded))


def clean_release_labels(value: str, *, album: bool = False) -> str:
    original = text(value)
    value = original
    while True:
        previous = value
        value = BRACKETS.sub(
            lambda match: ' ' if is_release_label(match[1] or match[2] or '', album=album) else match[0],
            value,
        )
        if value != previous:
            value = re.sub(r'(?:\s+[-–—]|:)\s+$', '', value)
        value = value.strip()
        for match in reversed(list(SEPARATOR.finditer(value))):
            if is_release_label(value[match.end():], album=album):
                value = value[:match.start()].rstrip()
                break
        if previous == value:
            return text(value) or original


def position(value: str) -> tuple[int, int]:
    match = re.fullmatch(r'\s*([0-9]{1,5})(?:\s*/\s*([0-9]{1,5}))?\s*', value)
    return (int(match[1]), int(match[2] or 0)) if match else (0, 0)


def read_position(audio, name: str, value: str) -> tuple[int, int]:
    number, total = position(value)
    declared = [position(v)[0] for alias in TOTAL_TAGS[name] for v in audio.get(alias, [])]
    return number, max([total, *declared])


def majority(values, default='') -> str:
    values = [value for value in values if value]
    if not values:
        return default
    chosen = Counter(map(key, values)).most_common(1)[0][0]
    return Counter(value for value in values if key(value) == chosen).most_common(1)[0][0]


def read_fields(audio) -> dict[str, str]:
    tags = {}
    for name in FIELDS:
        if isinstance(audio.tags, ID3):
            frame = audio.tags.get(FRAMES[name].__name__)
            values = frame.text if frame else []
        else:
            values = audio.get(name, [])
        tags[name] = str(values[0]) if values else ''
    return tags


def open_audio(path: Path):
    audio = mutagen.File(path, easy=True)
    if audio is None:
        raise ValueError('Unrecognized audio file')
    return audio


def read_tags(path: Path) -> dict[str, str]:
    return read_fields(open_audio(path))


def write_tags(path: Path, tags: dict[str, str]) -> None:
    audio = open_audio(path)
    original = read_fields(audio)
    totals = {
        alias: tags[name].partition('/')[2]
        for name, aliases in TOTAL_TAGS.items()
        for alias in aliases
        if tags[name].partition('/')[2] and audio.get(alias)
    }
    updates = {name: value for name, value in tags.items() if original[name] != value}
    updates.update({alias: value for alias, value in totals.items() if audio.get(alias) != [value]})
    if not updates:
        return
    if audio.tags is None:
        audio.add_tags()
    for name, value in updates.items():
        if isinstance(audio.tags, ID3):
            frame_type = FRAMES[name]
            audio.tags.delall(frame_type.__name__)
            if value:
                audio.tags.add(frame_type(encoding=3, text=[value]))
        elif value:
            audio[name] = [value]
        elif name in audio:
            del audio[name]
    audio.save()


@dataclass
class Track:
    source: Path
    original: dict[str, str]
    tags: dict[str, str]
    info: os.stat_result
    disc: int
    number: int
    disc_total: int
    track_total: int
    inferred_number: bool = False


@dataclass
class Item:
    track: Track
    destination: Path
    error: str = ''
    notes: list[str] = field(default_factory=list)


def linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def album_directory(path: Path) -> Path:
    return path.parent if DISC_FOLDER.fullmatch(path.name) else path


def scan(root: Path) -> tuple[list[Track], list[str]]:
    tracks, errors = [], []

    def walk_error(exc):
        errors.append(str(exc))

    for parent, directories, filenames in os.walk(root, onerror=walk_error):
        folder = Path(parent)
        directories[:] = sorted(d for d in directories if not linked(folder / d))
        for filename in sorted(filenames):
            path = folder / filename
            if path.suffix.lower() not in EXTENSIONS:
                continue
            try:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or linked(path):
                    continue
                audio = open_audio(path)
                original = read_fields(audio)
                tags = {name: text(value) for name, value in original.items()}
                filename_number = FILE_NUMBER.match(path.stem)
                stem_title = path.stem[filename_number.end():] if filename_number else path.stem
                tags['title'] = clean_release_labels(tags['title'] or stem_title)
                tags['album'] = clean_release_labels(tags['album'], album=True)
                disc_folder = DISC_FOLDER.fullmatch(folder.name) if folder != root else None
                disc, disc_total = read_position(audio, 'discnumber', tags['discnumber'])
                number, track_total = read_position(audio, 'tracknumber', tags['tracknumber'])
                disc = disc or (int(disc_folder[1]) if disc_folder else 1) or 1
                number = number or (int(filename_number[1]) if filename_number else 0)
                tracks.append(Track(path, original, tags, info, disc, number, disc_total, track_total))
            except (OSError, ValueError, mutagen.MutagenError) as exc:
                errors.append(f'{path}: {exc}')
    return tracks, errors


def group_albums(root: Path, tracks: list[Track]) -> dict[tuple[str, str], list[Track]]:
    folders = defaultdict(list)
    for track in tracks:
        folders[album_directory(track.source.parent) if track.source.parent != root else root].append(track)

    albums = defaultdict(list)
    for folder, contents in folders.items():
        album_names = {key(t.tags['album']) for t in contents if t.tags['album']}
        fallback = 'Unknown Album' if folder == root else clean_release_labels(folder.name, album=True)
        if folder != root and len(album_names) == 1:
            fallback = majority(t.tags['album'] for t in contents)
        by_title = defaultdict(list)
        for track in contents:
            track.tags['album'] = track.tags['album'] or fallback
            by_title[key(track.tags['album'])].append(track)
        local = defaultdict(list)
        for title, candidates in by_title.items():
            explicit = {key(t.tags['albumartist']) for t in candidates if t.tags['albumartist']}
            for track in candidates:
                # Distinct credits can identify unrelated albums with the same title.
                credit = ''
                if folder == root or len(explicit) > 1:
                    credit = key(track.tags['albumartist'] or track.tags['artist'])
                local[title, credit].append(track)
        for contents in local.values():
            artists = {key(t.tags['artist']) for t in contents if t.tags['artist']}
            album_artist = majority(t.tags['albumartist'] for t in contents)
            if not album_artist:
                album_artist = 'Various Artists' if len(artists) > 1 else majority(
                    (t.tags['artist'] for t in contents), 'Unknown Artist')
            for track in contents:
                track.tags['albumartist'] = album_artist
            albums[key(album_artist), key(contents[0].tags['album'])].extend(contents)
    return albums


def normalize_album(album: list[Track], album_artist: str) -> int:
    shared = {
        'album': majority(t.tags['album'] for t in album),
        'albumartist': album_artist,
        'date': majority(text(t.original['date']) for t in album),
        'genre': majority(text(t.original['genre']) for t in album),
    }
    disc_total = max(max(t.disc, t.disc_total) for t in album)
    by_disc = defaultdict(list)
    for track in album:
        by_disc[track.disc].append(track)
    for tracks in by_disc.values():
        used = {track.number for track in tracks if track.number}
        next_number = 1
        for track in sorted(tracks, key=lambda track: key(str(track.source))):
            if not track.number:
                while next_number in used:
                    next_number += 1
                track.number = next_number
                track.inferred_number = True
                used.add(next_number)
        total = max(max(used), *(t.track_total for t in tracks))
        for track in tracks:
            track.tags.update(shared)
            track.tags['artist'] = track.tags['artist'] or album_artist
            track.tags['tracknumber'] = f'{track.number}/{total}'
            track.tags['discnumber'] = f'{track.disc}/{disc_total}'
    return disc_total


def safe_component(value: str, budget: int = 200) -> str:
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', value).rstrip(' .') or '_'
    if re.match(r'^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)', safe, re.I):
        safe = '_' + safe
    # Keep within both UTF-8 byte and UTF-16 code unit limits.
    if len(safe.encode('utf-8')) <= budget and safe == value:
        return safe
    suffix = '~' + hashlib.sha256(value.encode()).hexdigest()[:8]
    stem = safe.encode('utf-8')[:budget - len(suffix)].decode('utf-8', errors='ignore').rstrip(' .')
    return stem + suffix


def build_plan(root: Path, output: Path, tracks: list[Track]) -> list[Item]:
    items = []
    destinations = Counter()
    albums = group_albums(root, tracks)
    spellings = defaultdict(list)
    for track in tracks:
        for field in ('artist', 'albumartist'):
            if track.tags[field]:
                spellings[key(track.tags[field])].append(track.tags[field])
    names = {identity: majority(values) for identity, values in spellings.items()}
    for album in albums.values():
        album_artist = names[key(album[0].tags['albumartist'])]
        disc_total = normalize_album(album, album_artist)
        for track in album:
            tags = track.tags
            tags['artist'] = names.get(key(tags['artist']), tags['artist'])
            prefix = f'{track.number:02d}'
            if disc_total > 1:
                prefix = f'{track.disc:02d}.{prefix}'
            folder = output / safe_component(album_artist) / safe_component(tags['album'])
            destination = folder / (safe_component(f'{prefix} - {tags["title"]}') + track.source.suffix.lower())
            item = Item(track, destination)
            if track.inferred_number:
                item.notes.append(f'Assigned track {track.number} from filename order')
            items.append(item)
            destinations[key(str(destination))] += 1
    for item in items:
        if destinations[key(str(item.destination))] > 1:
            item.error = 'Multiple tracks would use this destination'
    return sorted(items, key=lambda item: key(str(item.destination)))


def check_source(track: Track) -> None:
    if linked(track.source) or not os.path.samestat(track.info, track.source.stat()):
        raise ValueError('Source file was replaced since scan')
    current = track.source.stat()
    if (current.st_size, current.st_mtime_ns) != (track.info.st_size, track.info.st_mtime_ns):
        raise ValueError('Source file changed since scan')


def apply_item(item: Item, output: Path, *, move: bool) -> str:
    track, destination = item.track, item.destination
    folder = destination.parent
    if not destination.resolve().is_relative_to(output) or linked(destination):
        raise ValueError('Unsafe destination path')
    check_source(track)
    folder.mkdir(parents=True, exist_ok=True)
    if folder.resolve() != folder:
        raise ValueError('Destination folder redirects to another path')
    with tempfile.TemporaryDirectory(prefix='.organize-', dir=folder) as directory:
        staged = Path(directory) / destination.name
        shutil.copyfile(track.source, staged)
        check_source(track)
        write_tags(staged, track.tags)
        if read_tags(staged) != track.tags:
            raise ValueError('Written tags failed verification')
        if os.name == 'nt':
            publish = os.rename  # Windows rename fails if the destination exists.
        else:
            publish = os.link
        try:
            publish(staged, destination)
            status = 'Copied'
        except FileExistsError:
            if linked(destination) or not destination.is_file() or not filecmp.cmp(staged, destination, shallow=False):
                raise FileExistsError('Destination already exists with different content') from None
            status = 'Already organized'
        if move:
            check_source(track)
            track.source.unlink()
            status = 'Moved'
    return status
