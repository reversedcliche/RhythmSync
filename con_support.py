"""Rock Band CON support for RhythmSync (page 3.2.0).

A CON (an Xbox 360 STFS package, "CON " or "LIVE" at the start, usually no file extension) holds one or more songs:
songs/songs.dta (the song list), and per song songs/<short>/<short>.mid and .mogg. YARG plays a CON as it is and
looks for a music video next to it, named after the song's short name or the CON's file name (YARG v0.15.0,
SongEntry.PackedRBCON). It never reads a start time for a CON, so the delay has to be built into the video itself.

What this module does, all read-only on the CON:
  * read the package (our own reader, written from the published STFS layout)
  * parse songs.dta (our own reader for the DTA text format)
  * make a work folder per song that the rest of the tool already understands: song.ini (for the tool only),
    notes.mid, and the audio from the .mogg split into stems (song, vocals, drums, bass, guitar, keys, crowd) using
    the dta's track, pan and volume lists. Only plain moggs (version 0x0A) are read; anything else is reported as
    encrypted and left alone (no decryption, no keys).
  * the album cover (<short>_keep.png_xbox, a small texture) as .con_album.png in the work folder, for the song list
    only: it is small, so repairs don't use it.
  * "bake" the video for the CON: the synced video with its delay built in (start time zero), padded so YARG
    does not loop it, no audio track.

No paths are hard-coded; ffmpeg comes from PATH or the caller.
"""
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path

__version__ = "1.0.0"

BLOCK = 0x1000
PER_TABLE = 170                     # data blocks covered by one level-0 hash table
PER_TABLE2 = PER_TABLE * PER_TABLE  # ... by one level-1 table
CON_MAGIC = (b"CON ", b"LIVE", b"PIRS")
VIDEO_EXTS = (".mp4", ".mov", ".webm")   # what YARG v0.15.0 looks for next to a CON (no .mkv)
LOOP_LIMIT = 0.85                   # YARG loops a video shorter than 85 % of the song when the start time is zero
BAKE_MIN = 0.92                     # so a baked video is padded to at least 92 % of the song (a margin over 85 %)
MARKER = ".yarg_con.json"           # in each CON song's work folder
READING = ".con_reading_"           # a work folder while it is being made


class ConError(Exception):
    """A file that can't be used as a Rock Band CON; .kind is 'notcon', 'damaged', 'nosongs' or 'encrypted'."""
    def __init__(self, kind, msg):
        super().__init__(msg)
        self.kind = kind


def is_con(path):
    """True if the file starts like an Xbox 360 package. Cheap: reads 4 bytes."""
    try:
        p = Path(path)
        if not p.is_file() or p.stat().st_size < 0xD000:
            return False
        with open(p, "rb") as f:
            return f.read(4) in CON_MAGIC
    except OSError:
        return False


def file_sha256(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def con_signature(path):
    """Size + modification time: enough to notice that a CON was replaced (the hash is kept in the marker)."""
    st = Path(path).stat()
    return f"{st.st_size}:{int(st.st_mtime)}"


# ------------------------------------------------------------------------------------------------ STFS reader
class Stfs:
    """Read-only access to the files inside an STFS package."""

    def __init__(self, path):
        self.path = Path(path)
        self.f = open(self.path, "rb")
        self.size = self.path.stat().st_size
        try:
            self._read_header()
            self._read_table()
        except ConError:
            self.f.close()
            raise
        except Exception as e:      # anything odd in the header or table
            self.f.close()
            raise ConError("damaged", f"the package can't be read ({e})")

    def close(self):
        try:
            self.f.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def _at(self, off, n):
        self.f.seek(off)
        b = self.f.read(n)
        if len(b) != n:
            raise ConError("damaged", "The file is incomplete. Copy it into the Working folder again")
        return b

    def _read_header(self):
        magic = self._at(0, 4)
        if magic not in CON_MAGIC:
            raise ConError("notcon", "not an Xbox 360 package")
        hsize = struct.unpack(">I", self._at(0x340, 4))[0]
        if not 0x200 < hsize < 0x20000:
            raise ConError("damaged", "the package header is not valid")
        self.base = (hsize + 0xFFF) & ~0xFFF              # the first hash table starts here
        # One hash table per group of 170 blocks when the header ends at 0xB000 (every Rock Band CON seen);
        # otherwise two copies of each table (the "shift" doubles the room each level of tables takes). The
        # same rule YARG uses, so a CON that YARG reads is read the same way here.
        self.shift = 0 if self.base == 0xB000 else 1
        self.table_blocks = struct.unpack("<H", self._at(0x37C, 2))[0]
        self.table_start = int.from_bytes(self._at(0x37E, 3), "little")

    def _backing(self, n):
        """Index (in 4 KB blocks after the header) of data block n, counting the hash tables in between."""
        k = 1 << self.shift
        b = n + ((n // PER_TABLE) + 1) * k
        if n >= PER_TABLE:
            b += ((n // PER_TABLE2) + 1) * k
            if n >= PER_TABLE2:
                b += k
        return b

    def block_offset(self, n):
        return self.base + self._backing(n) * BLOCK

    def _next_block(self, n):
        """The next block of a file whose blocks are not consecutive, from the level-0 hash table."""
        group_first = (n // PER_TABLE) * PER_TABLE
        table = self.block_offset(group_first) - BLOCK      # the (active) table sits right before its group
        entry = table + (n % PER_TABLE) * 0x18
        return int.from_bytes(self._at(entry + 0x15, 3), "big")

    def _blocks(self, start, count, consecutive):
        if consecutive:
            return list(range(start, start + count))
        out, n = [], start
        for _ in range(count):
            out.append(n)
            n = self._next_block(n)
        return out

    def _read_table(self):
        raw = b"".join(self._at(self.block_offset(b), BLOCK)
                       for b in self._blocks(self.table_start, self.table_blocks, True))
        ents = []
        for i in range(0, len(raw), 0x40):
            e = raw[i:i + 0x40]
            nlen = e[0x28] & 0x3F
            if nlen == 0:
                continue
            ents.append({"name": e[:nlen].decode("utf-8", "replace"), "flags": e[0x28] & 0xC0,
                         "count": int.from_bytes(e[0x29:0x2C], "little"),
                         "start": int.from_bytes(e[0x2F:0x32], "little"),
                         "parent": struct.unpack(">h", e[0x32:0x34])[0],
                         "size": struct.unpack(">I", e[0x34:0x38])[0], "index": len(ents)})
        if not ents:
            raise ConError("damaged", "the package has no file table")
        by = {e["index"]: e for e in ents}

        def full(e, depth=0):
            if e["parent"] < 0 or depth > 32:
                return e["name"]
            p = by.get(e["parent"])
            return (full(p, depth + 1) + "/" + e["name"]) if p else e["name"]
        self.files = {}
        for e in ents:
            if e["flags"] & 0x80:       # a folder
                continue
            self.files[full(e).lower()] = e

    def read(self, name, limit=None):
        """The bytes of a file in the package (name like 'songs/songs.dta', any case)."""
        e = self.files.get(name.lower())
        if e is None:
            raise KeyError(name)
        size = e["size"] if limit is None else min(limit, e["size"])
        need = (size + BLOCK - 1) // BLOCK
        blocks = self._blocks(e["start"], min(need, e["count"]), bool(e["flags"] & 0x40))
        out = bytearray()
        for b in blocks:
            off = self.block_offset(b)
            if off + BLOCK > self.size and off + (size - len(out)) > self.size:
                raise ConError("damaged", "The file is incomplete. Copy it into the Working folder again")
            out += self._at(off, min(BLOCK, size - len(out)))
        return bytes(out[:size])

    def copy_to(self, name, dest):
        data = self.read(name)
        Path(dest).write_bytes(data)
        return len(data)


# ------------------------------------------------------------------------------------------------ DTA reader
_TOK = re.compile(r'\s+|;[^\n]*|"((?:[^"\\]|\\.)*)"|\'([^\']*)\'|([()\[\]{}])|([^\s()\[\]{}"\';]+)', re.S)


def parse_dta(text):
    """The DTA text as nested Python lists (strings, numbers, symbols as str)."""
    stack, cur = [], []
    for m in _TOK.finditer(text):
        s, q, br, at = m.group(1), m.group(2), m.group(3), m.group(4)
        if s is not None:
            cur.append(s.replace('\\"', '"').replace("\\q", '"'))
        elif q is not None:
            cur.append(q)
        elif br in ("(", "[", "{"):
            stack.append(cur)
            cur = []
        elif br in (")", "]", "}"):
            if stack:
                done, cur = cur, stack.pop()
                cur.append(done)
        elif at is not None:
            if re.fullmatch(r"-?\d+", at):
                cur.append(int(at))
            elif re.fullmatch(r"-?\d*\.\d+(e-?\d+)?|-?\d+\.\d*", at, re.I):
                cur.append(float(at))
            else:
                cur.append(at)
    while stack:                    # an unclosed list: keep what is there
        done, cur = cur, stack.pop()
        cur.append(done)
    return cur


def _get(node, key, default=None):
    """The rest of the first sub-list of node that starts with key."""
    if isinstance(node, list):
        for x in node:
            if isinstance(x, list) and x and x[0] == key:
                return x[1:]
    return default


def _one(node, key, default=None):
    v = _get(node, key)
    return v[0] if v else default


def _nums(v):
    out = []
    for x in v or []:
        if isinstance(x, list):
            out += _nums(x)
        elif isinstance(x, (int, float)):
            out.append(x)
    return out


def read_songs(dta_bytes):
    """The songs in a songs.dta: short name, title, artist, album, year, length, the mogg's channel layout."""
    enc = "latin-1"
    head = dta_bytes[:4000].lower()
    if b"utf8" in head or b"utf-8" in head:
        enc = "utf-8"
    try:
        text = dta_bytes.decode(enc)
    except UnicodeDecodeError:
        text = dta_bytes.decode("latin-1")
    songs = []
    for node in parse_dta(text):
        if not (isinstance(node, list) and node and isinstance(node[0], str)):
            continue
        song = _get(node, "song")
        if song is None:
            continue
        short = node[0]
        path = str(_one(song, "name", f"songs/{short}/{short}"))
        tracks = {}
        for t in (_get(song, "tracks") or []):
            # ((drum (0 1 2 3)) (bass (4 5)) ...) or (drum (0 1 2 3)) directly
            items = t if (isinstance(t, list) and t and isinstance(t[0], list)) else [t]
            for it in items:
                if isinstance(it, list) and it and isinstance(it[0], str):
                    tracks[it[0]] = [int(x) for x in _nums(it[1:])]
        pans = [float(x) for x in _nums(_get(song, "pans"))]
        vols = [float(x) for x in _nums(_get(song, "vols"))]
        crowd = [int(x) for x in _nums(_get(song, "crowd_channels"))]
        songs.append({
            "short": short, "title": str(_one(node, "name", short)), "artist": str(_one(node, "artist", "")),
            "album": str(_one(node, "album_name", "")), "year": _one(node, "year_released", ""),
            "length_ms": _one(node, "song_length", None), "path": path,
            "tracks": tracks, "pans": pans, "vols": vols, "crowd": crowd,
            "genre": str(_one(node, "genre", "")), "preview": _nums(_get(node, "preview")),
            "vocal_parts": _one(song, "vocal_parts", None),
        })
    return songs


def describe(path):
    """The songs in a CON: list of dicts as read_songs, plus mogg/mid presence and whether the audio is plain."""
    with Stfs(path) as s:
        try:
            dta = s.read("songs/songs.dta")
        except KeyError:
            raise ConError("nosongs", "no songs/songs.dta inside: not a Rock Band song package")
        songs = read_songs(dta)
        if not songs:
            raise ConError("nosongs", "songs.dta lists no songs")
        for sg in songs:
            base = sg["path"].strip("/")
            sg["mid"] = base + ".mid" if (base + ".mid").lower() in s.files else None
            sg["mogg"] = base + ".mogg" if (base + ".mogg").lower() in s.files else None
            sg["art"] = next((n for n in (f"{os.path.dirname(base)}/gen/{sg['short']}_keep.png_xbox",
                                       f"{os.path.dirname(base)}/gen/{os.path.basename(base)}_keep.png_xbox")
                              if n.lower() in s.files), None)
            sg["mogg_version"] = None
            if sg["mogg"]:
                head = s.read(sg["mogg"], limit=8)
                sg["mogg_version"] = struct.unpack("<I", head[:4])[0] if len(head) >= 4 else None
            sg["plain"] = sg["mogg_version"] == 0x0A
        return songs


# ------------------------------------------------------------------------------------------------ album cover
ART_MAX = 2048                      # pixels a side; Rock Band covers are 256 or 512
COVER = ".con_album.png"             # not album.png: that is the song's own picture, which repairs use


def cover_png(data):
    """The cover texture of a CON (.png_xbox) as the bytes of a PNG, or None when it isn't one we can read.
    The texture: a 32-byte header (bits per pixel at 1, format at 2, width at 7, height at 9), then DXT1 or DXT5
    blocks with their bytes swapped in pairs. Only sizes and numbers are taken from it, and they are checked first."""
    import numpy as np
    if len(data) < 32:
        return None
    fmt, w, h = struct.unpack("<I", data[2:6])[0], *struct.unpack("<HH", data[7:11])
    size = {8: 8, 24: 16}.get(fmt)                                  # bytes per 4x4 block: DXT1, DXT5
    if size is None or not (4 <= w <= ART_MAX and 4 <= h <= ART_MAX) or w % 4 or h % 4:
        return None
    bw, bh = w // 4, h // 4
    if len(data) < 32 + bw * bh * size:
        return None
    b = np.frombuffer(data, ">u2", bw * bh * size // 2, 32).reshape(-1, size // 2)[:, -4:].astype(np.uint32)
    c0, c1, bits = b[:, 0], b[:, 1], b[:, 2] | (b[:, 3] << 16)

    def rgb(c):
        r, g, u = c >> 11, (c >> 5) & 63, c & 31
        return np.stack([(r << 3) | (r >> 2), (g << 2) | (g >> 4), (u << 3) | (u >> 2)], 1)
    a, z = rgb(c0), rgb(c1)
    four = ((c0 > c1) | (fmt == 24))[:, None]
    pal = np.stack([a, z, np.where(four, (2 * a + z) // 3, (a + z) // 2), np.where(four, (a + 2 * z) // 3, 0)], 1)
    idx = (bits[:, None] >> (2 * np.arange(16, dtype=np.uint32))) & 3
    px = pal[np.arange(len(pal))[:, None], idx].astype(np.uint8)    # block, pixel, rgb
    img = px.reshape(bh, bw, 4, 4, 3).transpose(0, 2, 1, 3, 4).reshape(h, w * 3)
    raw = np.concatenate([np.zeros((h, 1), np.uint8), img], 1).tobytes()

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def save_cover(package, song, folder):
    """Writes the song's cover from the open CON to folder/.con_album.png. Returns its sha256, or "" when there is none.
    A cover never stops a song from being read."""
    try:
        png = cover_png(package.read(song["art"], limit=32 + ART_MAX * ART_MAX)) if song.get("art") else None
        if png is None:
            return ""
        (Path(folder) / COVER).write_bytes(png)
        return hashlib.sha256(png).hexdigest()
    except Exception:
        return ""


def move_cover(folder):
    """3.10.3 to 3.10.5 kept the cover as album.png, so repairs used it. Exactly that picture gets the new name; any
    other album.png is the user's and stays."""
    m, old = read_marker(folder) or {}, Path(folder) / "album.png"
    if m.get("art") and old.is_file() and file_sha256(old) == m["art"]:
        os.replace(old, Path(folder) / COVER)


def add_cover(con_path, folder):
    """For a song that was read before covers were (its marker has no "art"): adds the cover, once."""
    move_cover(folder)
    m = read_marker(folder)
    if not m or "art" in m:
        return False
    folder = Path(folder)
    art = ""
    for song in describe(con_path):
        if song["short"] == m["short"]:
            with Stfs(con_path) as s:
                art = save_cover(s, song, folder)
            break
    tmp = folder / (MARKER + ".tmp")
    tmp.write_text(json.dumps(dict(m, art=art), indent=1), encoding="utf-8")
    os.replace(tmp, folder / MARKER)
    return bool(art)


# ------------------------------------------------------------------------------------------------ work folders
STEM_ORDER = ("drum", "bass", "guitar", "keys", "vocals")
STEM_FILE = {"drum": "drums", "bass": "bass", "guitar": "guitar", "keys": "keys", "vocals": "vocals"}


def _ffmpeg(ffmpeg=None):
    return ffmpeg or shutil.which("ffmpeg") or "ffmpeg"


def _pan_expr(chans, pans, vols, nch):
    """An ffmpeg pan filter that mixes the given mogg channels to stereo with the dta's pans and volumes."""
    L, R = [], []
    for c in chans:
        if c >= nch:
            continue
        pan = pans[c] if c < len(pans) else 0.0
        g = 10 ** ((vols[c] if c < len(vols) else 0.0) / 20.0)
        gl, gr = g * min(1.0, 1.0 - pan), g * min(1.0, 1.0 + pan)
        if gl > 1e-4:
            L.append(f"{gl:.5f}*c{c}")
        if gr > 1e-4:
            R.append(f"{gr:.5f}*c{c}")
    if not L and not R:
        return None
    return f"pan=stereo|c0={'+'.join(L) or '0*c0'}|c1={'+'.join(R) or '0*c0'}"


def _probe_channels(ogg, ffmpeg):
    ffprobe = str(Path(_ffmpeg(ffmpeg)).with_name("ffprobe" + (".exe" if os.name == "nt" else "")))
    if not Path(ffprobe).exists():
        ffprobe = shutil.which("ffprobe") or "ffprobe"
    out = subprocess.run([ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=channels",
                          "-of", "csv=p=0", str(ogg)], capture_output=True, text=True)
    try:
        return int(out.stdout.strip().splitlines()[0])
    except Exception:
        return 0


def safe_name(s, limit=90):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(s)).strip(" .")
    return (s[:limit].rstrip(" .") or "song")


DEVICE_NAMES = re.compile(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?$")


def plain_name(s):
    """True when s, from a CON or a marker file, is safe as a file name inside one folder: no path, no drive, no
    Windows device name."""
    if not isinstance(s, str) or not s.strip():
        return False
    t = s.lstrip(" ")                   # Windows allows spaces at the start, and some CONs have them
    return len(s) <= 200 and safe_name(t, 200) == t and not DEVICE_NAMES.match(t)


def find_work_folder(working, con_name, short):
    """The work folder already made for this song of this CON (found by its marker), or None."""
    try:
        for p in Path(working).iterdir():
            if p.is_dir() and (p / MARKER).is_file():
                m = read_marker(p)
                if m and m.get("con_name") == con_name and m.get("short") == short:
                    return p.name
    except OSError:
        pass
    return None


def work_folder_name(working, song):
    """A new work folder's name: "Artist - Title (CON)", "(CON 2)" if that is taken."""
    base = safe_name(f"{song['artist']} - {song['title']}" if song["artist"] else song["title"], 120)
    name, k = f"{base} (CON)", 2
    while (Path(working) / name).exists():
        name, k = f"{base} (CON {k})", k + 1
    return name


def make_work_folder(con_path, song, folder, ffmpeg=None, log=print):
    """Fill folder with song.ini, notes.mid and the stems of one song of the CON. Returns the marker dict."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / ".con_mogg.ogg"
    with Stfs(con_path) as s:
        if song.get("mid"):
            s.copy_to(song["mid"], folder / "notes.mid")
        if not song.get("plain"):
            raise ConError("encrypted", "Its audio is encrypted, so RhythmSync can't use it")
        mogg = s.read(song["mogg"])
        art = save_cover(s, song, folder)
    start = struct.unpack("<I", mogg[4:8])[0]
    if not 8 <= start < len(mogg) or mogg[start:start + 4] != b"OggS":
        raise ConError("damaged", "the audio inside the CON is not a readable mogg")
    tmp.write_bytes(mogg[start:])
    del mogg
    ff = _ffmpeg(ffmpeg)
    nch = _probe_channels(tmp, ffmpeg)
    if nch <= 0:
        tmp.unlink(missing_ok=True)
        raise ConError("damaged", "the audio inside the CON can't be decoded")
    used, stems = set(), {}
    for t in STEM_ORDER:
        ch = [c for c in song["tracks"].get(t, []) if c < nch]
        if ch:
            stems[STEM_FILE[t]] = ch
            used.update(ch)
    crowd = [c for c in song.get("crowd", []) if c < nch and c not in used]
    if crowd:
        stems["crowd"] = crowd
        used.update(crowd)
    rest = [c for c in range(nch) if c not in used]
    if rest:
        stems["song"] = rest
    written = []
    for name, ch in stems.items():
        expr = _pan_expr(ch, song["pans"], song["vols"], nch)
        if not expr:
            continue
        out = folder / f"{name}.ogg"
        cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(tmp), "-af", expr,
               "-c:a", "libvorbis", "-q:a", "6", str(out)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0 or not out.is_file():
            tmp.unlink(missing_ok=True)
            raise ConError("damaged", f"could not write {name}.ogg: {r.stderr.strip()[:200]}")
        written.append(out.name)
    if not any(n.startswith(("song", "vocals")) for n in written):
        # nothing to sync against: mix everything into song.ogg
        expr = _pan_expr(list(range(nch)), song["pans"], song["vols"], nch)
        r = expr and subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(tmp), "-af", expr,
                                     "-c:a", "libvorbis", "-q:a", "6", str(folder / "song.ogg")], capture_output=True)
        if r and r.returncode == 0:
            written.append("song.ogg")
    tmp.unlink(missing_ok=True)
    ini = ["[song]", f"name = {song['title']}", f"artist = {song['artist']}"]
    if song["album"]:
        ini.append(f"album = {song['album']}")
    if song["year"]:
        ini.append(f"year = {song['year']}")
    if song["genre"]:
        ini.append(f"genre = {song['genre']}")
    if song["length_ms"]:
        ini.append(f"song_length = {int(song['length_ms'])}")
    keep = None                     # read again from a replaced CON: the delay already found is kept
    if (folder / "song.ini").is_file():
        for ln in (folder / "song.ini").read_text(encoding="utf-8", errors="replace").splitlines():
            k, _, v = ln.partition("=")
            if k.strip().lower() == "video_start_time" and v.strip():
                keep = v.strip()
    if keep:        # no line at all until Sync finds the delay (a 0 here would read as "already synced at 0")
        ini.append(f"video_start_time = {keep}")
    ini.append("; made by RhythmSync from a Rock Band CON, for the tool only: the CON itself is never changed")
    (folder / "song.ini").write_text("\n".join(ini) + "\n", encoding="utf-8")
    marker = {"con": str(Path(con_path).resolve()), "con_name": Path(con_path).name, "short": song["short"],
              "title": song["title"], "artist": song["artist"], "sig": con_signature(con_path),
              "sha256": file_sha256(con_path), "stems": written, "channels": nch, "tool": __version__, "art": art}
    (folder / MARKER).write_text(json.dumps(marker, indent=1), encoding="utf-8")
    return marker


def read_marker(folder):
    """The marker of a work folder, or None. Song folders get shared, so its names are checked, not trusted."""
    try:
        m = json.loads((Path(folder) / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return m if isinstance(m, dict) and plain_name(m.get("con_name")) and plain_name(m.get("short")) else None


def video_name_for(con_path, short, multi, existing_dir=None):
    """The file name YARG will find next to the CON for this song (YARG looks for the short name first, then the
    CON's full file name, then the name without extension). One-song CON: the CON's file name, unless a short-name
    video is already in the destination folder (that one would win, so it is replaced instead). Packs: short name."""
    if not plain_name(short) or not plain_name(Path(con_path).name):
        raise ValueError("the song's short name in this CON can't be used as a file name")
    if multi:
        return short + ".mp4"
    if existing_dir is not None:
        for ext in VIDEO_EXTS:
            if (Path(existing_dir) / (short + ext)).is_file():
                return short + ext if ext == ".mp4" else short + ".mp4"
    return Path(con_path).name + ".mp4"


def videos_that_win(dest_dir, con_name, short, mine):
    """Videos next to a CON that YARG would pick before `mine`."""
    out = []
    names = [short, con_name] + ([Path(con_name).stem] if Path(con_name).stem != con_name else [])
    for n in names:
        for ext in VIDEO_EXTS:
            p = Path(dest_dir) / (n + ext)
            if p.name == mine:
                return out
            if p.is_file():
                out.append(p)
    return out


# ------------------------------------------------------------------------------------------------ bake
def _probe_duration(path, ffmpeg=None):
    ffprobe = str(Path(_ffmpeg(ffmpeg)).with_name("ffprobe" + (".exe" if os.name == "nt" else "")))
    if not Path(ffprobe).exists():
        ffprobe = shutil.which("ffprobe") or "ffprobe"
    r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration:stream=r_frame_rate,width,height",
                        "-select_streams", "v:0", "-of", "json", str(path)], capture_output=True, text=True)
    j = json.loads(r.stdout or "{}")
    st = (j.get("streams") or [{}])[0]
    num, _, den = str(st.get("r_frame_rate", "30/1")).partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 30.0
    return float((j.get("format") or {}).get("duration") or 0), fps, st.get("width"), st.get("height")


def song_length_s(folder):
    """The song's length for the loop rule: the longest of the dta's song_length and the stems."""
    folder = Path(folder)
    best = 0.0
    try:
        for ln in (folder / "song.ini").read_text(encoding="utf-8", errors="replace").splitlines():
            k, _, v = ln.partition("=")
            if k.strip().lower() == "song_length":
                best = max(best, float(v) / 1000.0)
    except (OSError, ValueError):
        pass
    for p in folder.glob("*.ogg"):
        if p.name.startswith("."):
            continue
        try:
            best = max(best, _probe_duration(p)[0])
        except Exception:
            pass
    return best


def bake_plan(delay_ms, video_s, song_s):
    """What the baked video needs: cut from the front (positive delay), black at the front (negative), black at
    the end so YARG doesn't loop it."""
    d = float(delay_ms or 0) / 1000.0
    cut, lead = (d, 0.0) if d > 0 else (0.0, -d)
    body = max(0.0, video_s - cut)
    length = lead + body
    tail = max(0.0, BAKE_MIN * song_s - length) if song_s else 0.0
    return {"cut": round(cut, 3), "lead": round(lead, 3), "tail": round(tail, 3), "length": round(length + tail, 3)}


def bake(video, out, delay_ms, song_s, venc_args, ffmpeg=None, log=print, check_copy=None):
    """Write `out`: `video` with `delay_ms` built in (start time zero), constant frame rate, black at the end so
    YARG doesn't loop it, no audio track. ONE video encode: the video is encoded once together with its own audio
    (cut and padded the same way, so the pair stays in step); the final file is that encode with the audio
    dropped by a stream copy. If check_copy is given, the with-audio encode is kept there (for a sync check at
    delay zero). Returns the plan."""
    ff = _ffmpeg(ffmpeg)
    dur, fps, w, h = _probe_duration(video, ffmpeg)
    fps = round(fps, 3) if 5 < fps < 121 else 30.0
    plan = bake_plan(delay_ms, dur, song_s)
    has_audio = _has_audio(video, ffmpeg)
    vf = [f"fps={fps}"]
    if plan["lead"] > 0 or plan["tail"] > 0:
        vf.append(f"tpad=start_duration={plan['lead']}:stop_duration={plan['tail']}:start_mode=add:"
                  "stop_mode=add:color=black")
    vf.append("format=yuv420p")
    af = []
    if plan["lead"] > 0:
        af.append(f"adelay={int(round(plan['lead'] * 1000))}:all=1")
    af.append("apad")
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(video)]
    if plan["cut"] > 0:
        cmd += ["-ss", f"{plan['cut']:.3f}"]        # output-side: decodes from the start, frame-accurate
    cmd += ["-map", "0:v:0", "-vf", ",".join(vf), "-fps_mode", "cfr"] + list(venc_args)
    if has_audio:
        cmd += ["-map", "0:a:0", "-af", ",".join(af), "-c:a", "aac", "-b:a", "160k", "-ac", "2"]
    cmd += ["-sn", "-dn", "-t", f"{plan['length']:.3f}", "-movflags", "+faststart"]
    tmp = Path(str(out) + ".withaudio.mp4")
    log("Making the video for the CON: " + " ".join(cmd[cmd.index("-map"):]) + " " + tmp.name)
    r = subprocess.run(cmd + [str(tmp)], capture_output=True, text=True)
    if r.returncode != 0 or not tmp.is_file():
        tmp.unlink(missing_ok=True)
        raise RuntimeError("ffmpeg could not make the video: " + r.stderr.strip()[-400:])
    part = Path(str(out) + ".part.mp4")
    r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(tmp), "-map", "0:v:0", "-c", "copy",
                        "-an", "-movflags", "+faststart", str(part)], capture_output=True, text=True)
    if r.returncode != 0 or not part.is_file():
        tmp.unlink(missing_ok=True)
        part.unlink(missing_ok=True)
        raise RuntimeError("ffmpeg could not drop the audio track: " + r.stderr.strip()[-400:])
    os.replace(part, out)
    if check_copy:
        os.replace(tmp, check_copy)
    else:
        tmp.unlink(missing_ok=True)
    plan.update(fps=fps, source_s=round(dur, 3), had_audio=has_audio,
                out_s=round(_probe_duration(out, ffmpeg)[0], 3))
    return plan


def _has_audio(path, ffmpeg=None):
    ffprobe = str(Path(_ffmpeg(ffmpeg)).with_name("ffprobe" + (".exe" if os.name == "nt" else "")))
    if not Path(ffprobe).exists():
        ffprobe = shutil.which("ffprobe") or "ffprobe"
    r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0",
                        str(path)], capture_output=True, text=True)
    return bool(r.stdout.strip())


# ------------------------------------------------------------------------------------------------ command line
def _cli():
    import argparse
    ap = argparse.ArgumentParser(description="Rock Band CON support for RhythmSync")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("info", help="list the songs in a CON")
    a.add_argument("con")
    a = sub.add_parser("extract", help="make the work folders for a CON's songs")
    a.add_argument("con")
    a.add_argument("--working", required=True)
    a.add_argument("--ffmpeg")
    a = sub.add_parser("bake", help="build a song's delay into its video")
    a.add_argument("--video", required=True)
    a.add_argument("--out", required=True)
    a.add_argument("--delay", type=float, required=True)
    a.add_argument("--song-length", type=float, help="seconds (default: from the song folder)")
    a.add_argument("--self-check", metavar="FOLDER", help="measure the result at delay zero against FOLDER's audio")
    a.add_argument("--check-copy", help="also keep the with-audio encode here (for a sync check)")
    a.add_argument("--ffmpeg")
    args = ap.parse_args()
    if args.cmd == "info":
        try:
            for s in describe(args.con):
                print(json.dumps({k: s[k] for k in ("short", "artist", "title", "mogg_version", "plain", "mid")},
                                 ensure_ascii=False))
        except ConError as e:
            print(f"{e.kind}: {e}")
            return 2
    elif args.cmd == "extract":
        return extract_all(args.con, args.working, args.ffmpeg)
    elif args.cmd == "bake":
        venc = _venc_for(args.video)
        L = args.song_length or song_length_s(Path(args.video).parent)
        chk = args.check_copy or (str(args.out) + ".check.mp4" if args.self_check else None)
        try:
            plan = bake(args.video, args.out, args.delay, L, venc, args.ffmpeg, check_copy=chk)
        except RuntimeError as e:
            print(str(e))
            return 1
        plan["venc"] = venc
        plan["song_s"] = round(L, 3)
        if args.self_check:
            # 1. pictures: the made video at t must show the source video's frame at t + delay
            fr = frames_match(args.video, args.out, args.delay, L)
            plan["frames"] = fr
            # 2. sound, when the video's audio can be measured at all: the made video, measured against the
            # song's audio, must be the source video shifted by exactly the delay (a repaired video's overall
            # measure can sit a little off its delay, so the source is the reference, not zero)
            src_off = self_check(args.self_check, args.video)
            off = self_check(args.self_check, chk) if src_off is not None else None
            if not args.check_copy:
                Path(chk).unlink(missing_ok=True)
            want = None if src_off is None else src_off - args.delay
            err = None if (off is None or want is None) else off - want
            plan.update(check_ms=off, check_expected_ms=want, check_err_ms=err)
            bad = []
            if not fr["ok"]:
                bad.append(f"its pictures don't match the synced video ({fr['why']})")
            if src_off is not None and (err is None or abs(err) > 12):
                bad.append(f"its sound measures {off} ms at delay zero, expected {want:+.1f} ms")
            if bad:
                Path(args.out).unlink(missing_ok=True)
                print("The made video does not line up: " + "; ".join(bad) + ". Not kept.")
                print("RESULT_JSON: " + json.dumps(dict(plan, failed=True)))
                return 1
            print(f"Checked: the pictures match the synced video at {fr['checked']} spots"
                  + (f", and the sound lines up at delay zero ({off:+.1f} ms; the source video at its delay gives "
                     f"{want:+.1f} ms, a difference of {err:+.1f} ms)." if err is not None else
                     " (the video's own sound can't be measured against the song, so only the pictures were checked)."))
        print("RESULT_JSON: " + json.dumps(plan))
    return 0


def _gray(path, t, ffmpeg=None):
    r = subprocess.run([_ffmpeg(ffmpeg), "-v", "error", "-ss", f"{max(0.0, t):.4f}", "-i", str(path), "-frames:v", "1",
                        "-vf", "scale=96:54,format=gray", "-f", "rawvideo", "-"], capture_output=True)
    return r.stdout if len(r.stdout) == 96 * 54 else None


def _mad(a, b):
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a) if a and b else None


def frames_match(src, baked, delay_ms, song_s, ffmpeg=None):
    """The made video's frame at t against the source's at t + delay, at a few spots (and against the source
    3 s away, so a still scene can't pass for a match by luck). Black is expected where the plan pads."""
    d = float(delay_ms) / 1000.0
    src_len = _probe_duration(src, ffmpeg)[0]
    out_len = _probe_duration(baked, ffmpeg)[0]
    checked, fails = 0, []
    for t in (5.0, 0.35 * song_s, 0.7 * song_s):
        if t >= out_len - 1:
            continue
        b = _gray(baked, t, ffmpeg)
        if t + d < 0:                       # the black lead-in
            checked += 1
            if b is None or sum(b) / len(b) > 24:
                fails.append(f"{t:.0f} s should be black")
            continue
        if t + d > src_len - 1:
            continue
        m = _mad(b, _gray(src, t + d, ffmpeg))
        far = _mad(b, _gray(src, t + d + 3.0 if t + d + 3.0 < src_len - 1 else t + d - 3.0, ffmpeg))
        checked += 1
        if m is None or not (m <= 4.0 or (far is not None and m <= 0.5 * far)):
            fails.append(f"at {t:.0f} s: difference {m}, {far} 3 s away")
    ok = checked >= 2 and not fails
    return {"ok": ok, "checked": checked, "why": "; ".join(fails) or ("too few spots to check" if not ok else "")}


def self_check(folder, video):
    """Measure `video` against the song folder's audio with the tool; the offset in ms (about 0 when right)."""
    tool = Path(__file__).resolve().parent / "yarg_sync.py"
    cmd = [sys.executable, str(tool), "--folder", str(folder), "measure", "--video", str(video), "--no-cache"]
    f = Path(folder)
    if not any((f / n).is_file() for n in ("song.ogg", "vocals.ogg")):
        stems = sorted(f.glob("*.ogg"), key=lambda p: -p.stat().st_size)
        if stems:
            cmd += ["--song", str(stems[0])]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    for ln in r.stdout.splitlines():
        if "For song.ini: video_start_time =" in ln:
            try:
                return float(ln.split("=")[1])
            except ValueError:
                return None
    return None


def _venc_for(video):
    """The repair encoder settings from the tool (same encoder and quality as Repair; the codec comes from the
    GUI's setting through YARG_SYNC_VIDEO_CODEC, as for Repair)."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import yarg_sync as ys
        return ys._venc(video)
    except Exception:
        return ["-c:v", "libx264", "-crf", "18", "-preset", "medium"]


GENERATED = ("song.ini", "notes.mid", COVER, MARKER)       # + the stems: what reading a CON writes into a work folder


def extract_all(con, working, ffmpeg=None, log=print):
    """Make (or refresh) the work folders for every song of a CON; prints one JSON line per song. Each song is
    read into a temporary folder first and only moved into place when it is complete, so a CON that fails
    half-way leaves nothing behind. Reading a replaced CON again refreshes the chart, audio and song.ini (the
    delay already found is kept) and leaves the video, anchors and everything else alone."""
    try:
        songs = describe(con)
    except ConError as e:
        print("CONRESULT " + json.dumps({"con": str(con), "error": e.kind, "why": str(e)}))
        return 2
    working = Path(working)
    con_name = Path(con).name
    rc = 0
    for sg in songs:
        name = find_work_folder(working, con_name, sg["short"])
        fresh = name is None
        if fresh:
            name = work_folder_name(working, sg)
        res = {"con": str(con), "short": sg["short"], "folder": name, "title": sg["title"], "artist": sg["artist"]}
        if not plain_name(sg["short"]) or not plain_name(con_name):
            res.update(error="damaged", why="its name inside the CON can't be used as a file name")
        elif not sg.get("mogg") or not sg.get("mid"):
            res.update(error="damaged", why="the song's chart or audio is missing from the CON")
        elif not sg["plain"]:
            res.update(error="encrypted", why="Its audio is encrypted, so RhythmSync can't use it")
        else:
            tmp = working / f"{READING}{safe_name(sg['short'], 40)}_{os.getpid()}"
            try:
                log(f"reading {sg['short']} ({sg['artist']} - {sg['title']})")
                if tmp.exists():
                    shutil.rmtree(tmp)
                tmp.mkdir()
                if not fresh and (working / name / "song.ini").is_file():
                    shutil.copy2(working / name / "song.ini", tmp / "song.ini")     # keeps the delay
                make_work_folder(con, sg, tmp, ffmpeg, log)
                if fresh:
                    os.replace(tmp, working / name)
                else:
                    dest = working / name
                    move_cover(dest)
                    (dest / COVER).unlink(missing_ok=True)                # the replaced CON may have no cover
                    for f in os.listdir(tmp):
                        os.replace(tmp / f, dest / f)
                    tmp.rmdir()
                hide(working / name)
            except ConError as e:
                res.update(error=e.kind, why=str(e))
                rc = 2
            except Exception as e:
                res.update(error="damaged", why=f"could not read it ({e})")
                rc = 2
            finally:
                if tmp.exists():
                    shutil.rmtree(tmp, ignore_errors=True)            # only what this run wrote
        print("CONRESULT " + json.dumps(res, ensure_ascii=False), flush=True)
    return rc


def hide(path):
    """Mark a folder hidden in Explorer (Windows); the GUI still lists it."""
    if os.name == "nt":
        try:
            import ctypes
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.GetFileAttributesW.restype = ctypes.c_uint32
            a = k.GetFileAttributesW(str(path))
            if a != 0xFFFFFFFF:
                k.SetFileAttributesW(str(path), a | 0x02)
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(_cli())
