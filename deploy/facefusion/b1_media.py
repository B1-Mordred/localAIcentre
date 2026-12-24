"""Fixed-root FaceFusion library. Run as the media UID, never the supervisor UID."""
import contextlib
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from urllib.parse import quote
import uuid

VIDEO = {".mp4":"video/mp4", ".mov":"video/quicktime", ".mkv":"video/x-matroska",
         ".webm":"video/webm", ".avi":"video/x-msvideo", ".m4v":"video/mp4"}
IMAGE = {".png":"image/png", ".jpg":"image/jpeg", ".jpeg":"image/jpeg", ".webp":"image/webp"}
TYPES = {**VIDEO, **IMAGE}
HEX = re.compile(r"[a-f0-9]{64}")
BIN = ".b1-trash"
UPLOADS = ("temp", "gradio")
DIR = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY


class Error(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def valid(name):
    return (isinstance(name, str) and name and not name.startswith(".")
            and name == name.strip() and "/" not in name and "\\" not in name
            and all(c.isprintable() for c in name) and Path(name).suffix.lower() in TYPES
            and len(name.encode()) <= 255)


@contextlib.contextmanager
def directory(root, parts, create=False):
    fd = os.open(root, DIR)
    try:
        for part in parts:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, mode=0o700, dir_fd=fd)
            new = os.open(part, DIR, dir_fd=fd)
            os.close(fd)
            fd = new
        yield fd
    finally:
        os.close(fd)


def jobs(root):
    protected, inputs, outputs = set(), set(), set()
    for state in ("queued", "drafted", "completed", "failed"):
        try:
            with directory(root, ("jobs", state)) as folder:
                for file in os.listdir(folder):
                    if not file.endswith(".json"):
                        continue
                    fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
                    with os.fdopen(fd, "rb") as stream:
                        info = os.fstat(fd)
                        if not stat.S_ISREG(info.st_mode) or info.st_size > 8_388_608:
                            raise Error(409, "Cannot verify job references.")
                        data = json.load(stream)
                    for step in data["steps"]:
                        args = step["args"]
                        refs = {p for p in (args.get("source_paths") or []) + [args.get("target_path")] if p}
                        output = args.get("output_path") or ""
                        if state in ("queued", "drafted"):
                            protected.update(refs | {output})
                        outputs.add(Path(output).name)
                        inputs.update(refs)
        except FileNotFoundError:
            if (root / "jobs" / state).exists():
                raise Error(409, "Job list changed. Retry shortly.")
        except (ValueError, KeyError, TypeError):
            raise Error(409, "Cannot verify job references. Retry shortly.")
    return protected, inputs, outputs


def folders(root):
    yield ("output",), "output"
    with contextlib.suppress(FileNotFoundError):
        with directory(root, UPLOADS) as d:
            for name in os.listdir(d):
                if HEX.fullmatch(name):
                    yield UPLOADS + (name,), name
    with contextlib.suppress(FileNotFoundError):
        with directory(root, (BIN,)) as d:
            for batch in os.listdir(d):
                if re.fullmatch("[a-f0-9]{32}", batch):
                    with directory(root, (BIN,batch)) as sub:
                        for origin in os.listdir(sub):
                            if origin == "output" or HEX.fullmatch(origin):
                                yield (BIN, batch, origin), origin


def fingerprint(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def catalog(root):
    protected, inputs, outputs = jobs(root)
    records = {}
    for parts, origin in folders(root):
        try:
            with directory(root, parts) as parent:
                for name in os.listdir(parent):
                    if not valid(name):
                        continue
                    try:
                        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
                        continue
                    trash = parts[0] == BIN
                    uploaded = origin != "output"
                    path = str(Path("/data", *parts, name))
                    if not trash and uploaded and path not in inputs:
                        if name in outputs or name in {"image.webp", "image.png", "video.mp4"}:
                            continue
                    if not trash and not uploaded and path in protected:
                        continue
                    stamp = fingerprint(info)
                    key = hashlib.sha256(repr((parts, name, stamp)).encode()).hexdigest()
                    ext = Path(name).suffix.lower()
                    item = dict(id=key, name=name, bytes=info.st_size, modified=int(info.st_mtime),
                                kind="video" if ext in VIDEO else "image", upload=uploaded, trash=trash,
                                protected=path in protected, mime=TYPES[ext])
                    records[key] = (item, parts, stamp)
        except (NotADirectoryError, FileNotFoundError):
            continue
    return records


def check(info, stamp):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or fingerprint(info) != stamp:
        raise Error(409, "File changed. Refresh the library.")


def open_media(root, entry):
    item, parts, stamp = entry
    with directory(root, parts) as folder:
        fd = os.open(item["name"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    try:
        check(os.fstat(fd), stamp)
    except Exception:
        os.close(fd)
        raise
    return os.fdopen(fd, "rb")


def move(src, name, dst, target):
    # Linux RENAME_NOREPLACE prevents an intervening render or restore being overwritten.
    if ctypes.CDLL(None, use_errno=True).renameat2(src, os.fsencode(name), dst, os.fsencode(target), 1):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def change(root, entry, action, new_name=None):
    item, parts, stamp = entry
    name = item["name"]
    if item["protected"] or item["trash"] != (action in ("restore","purge")):
        raise Error(409, "File is protected or not in the expected collection.")
    if action == "rename":
        if not valid(new_name) or Path(new_name).suffix.lower() != Path(name).suffix.lower():
            raise Error(400, "Use a simple filename and keep the original extension.")
        if item["upload"] and new_name in ("image.webp", "image.png", "video.mp4"):
            raise Error(400, "Reserved preview name.")
        dest = parts
    elif action == "trash":
        dest = (BIN, uuid.uuid4().hex, parts[-1])
    elif action == "restore":
        dest = UPLOADS + (parts[-1],) if item["upload"] else ("output",)
    elif action != "purge":
        raise Error(400, "Unknown action.")
    if action in ("rename", "restore"):
        target = new_name if action == "rename" else name
        protected, _, outputs = jobs(root)
        if str(Path("/data", *dest, target)) in protected or (action == "rename" and item["upload"] and target in outputs):
            raise Error(409, "Destination reserved by a job.")
    with directory(root, parts) as src:
        check(os.stat(name, dir_fd=src, follow_symlinks=False), stamp)
        if action == "purge":
            os.unlink(name, dir_fd=src)
        else:
            with directory(root, dest, create=action in ("trash","restore")) as dst:
                move(src, name, dst, new_name if action == "rename" else name)
    if item["trash"]:
        for folder in (parts, parts[:2]):
            with contextlib.suppress(OSError), directory(root, folder[:-1]) as d:
                os.rmdir(folder[-1], dir_fd=d)


def byte_range(value, size):
    if not value:
        return 0, size
    m = re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})", value)
    if m:
        start, end = m.groups()
        if start:
            lo, hi = int(start), min(size, int(end)+1) if end else size
        else:
            lo, hi = max(0, size-int(end or 0)), size
        if lo < hi:
            return lo, hi
    raise Error(416, "Range not satisfiable.")


def header(status, headers):
    sys.stdout.buffer.write(json.dumps([status, headers]).encode() + b"\n")
    sys.stdout.buffer.flush()


def reply(status, obj, **headers):
    data = json.dumps(obj).encode()
    header(status, {"Content-Type":"application/json","Content-Length":len(data), **headers})
    sys.stdout.buffer.write(data)


def probe(stream, thumbnail):
    # Seekable stdin only. Never let a playlist read another file or make network requests.
    common = ["-v","error","-protocol_whitelist","fd","-format_whitelist",
              "mov,matroska,webm,avi,jpeg_pipe,png_pipe,webp_pipe","-max_alloc","134217728","-threads","1"]
    if thumbnail:
        args = ["/usr/bin/ffmpeg", *common, "-i","fd:","-an","-sn","-frames:v","1","-filter_threads","1",
                "-vf","scale=320:180:force_original_aspect_ratio=decrease","-threads","1",
                "-f","image2pipe","-vcodec","mjpeg","pipe:1"]
    else:
        args = ["/usr/bin/ffprobe", *common, "-select_streams","v:0","-show_entries",
                "stream=width,height:format=duration","-of","json","-i","fd:"]
    try:
        data = subprocess.run(args, stdin=stream, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=7, check=True).stdout
        if thumbnail:
            if not data.startswith(b"\xff\xd8"):
                raise ValueError
            return data
        video = json.loads(data)
        track = video["streams"][0]
        return dict(width=track["width"],height=track["height"],
                    duration=float(video.get("format",{}).get("duration") or 0))
    except (ValueError, KeyError, IndexError, subprocess.SubprocessError):
        raise Error(422, "Preview unavailable. Download the original instead.")


def handle(root, req):
    import fcntl
    action, key = req["action"], req.get("id")
    changing = action in ("rename", "trash", "restore", "purge")
    with directory(root, ("output",)) as guard:
        if changing:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        entries = catalog(root)
        if action == "list":
            fs = os.statvfs(root)
            return reply(200, dict(items=[r[0] for r in entries.values()],free=fs.f_bavail*fs.f_frsize,
                                   total=fs.f_blocks*fs.f_frsize,editor=req["editor"],busy=req["busy"]))
        if key not in entries:
            raise Error(404, "File no longer available. Refresh the library.")
        entry = entries[key]
        item = entry[0]
        if changing:
            if req["busy"] or (req["editor"] and item["upload"]):
                raise Error(409, "Wait for rendering to finish and close the editor before changing uploads.")
            change(root, entry, action, req.get("name"))
            return reply(200, {"ok":True})
    with open_media(root, entry) as stream:
        if action == "metadata":
            return reply(200, probe(stream, False))
        if action == "thumbnail":
            data = probe(stream, True)
            header(200, {"Content-Type":"image/jpeg","Content-Length":len(data)})
            return sys.stdout.buffer.write(data)
        if action not in ("play", "download"):
            raise Error(400, "Invalid action.")
        size = item["bytes"]
        tag = '"' + key + '"'
        requested = req.get("range") if req.get("if_range") in (None, "", tag) else None
        try:
            lo, hi = byte_range(requested, size)
        except Error as exc:
            return reply(416, {"detail":str(exc)}, **{"Content-Range":f"bytes */{size}"})
        disp = "attachment" if action=="download" else "inline"
        headers = {"Content-Type":item["mime"],"Accept-Ranges":"bytes","ETag":tag,
                   "Content-Disposition":disp + "; filename*=UTF-8''" + quote(item["name"],safe=""),
                   "Content-Length":hi-lo}
        if requested:
            headers["Content-Range"] = f"bytes {lo}-{hi-1}/{size}"
        header(206 if requested else 200, headers)
        if req.get("head"):
            return
        stream.seek(lo)
        while lo < hi:
            data = stream.read(min(256*1024,hi-lo))
            if not data:
                break
            sys.stdout.buffer.write(data)
            lo += len(data)


if __name__ == "__main__":
    if os.getuid() == 0:
        sys.exit("Unprivileged execution required")
    os.umask(0o077)
    try:
        handle(Path("/data"), json.loads(sys.stdin.buffer.readline(16384)))
    except BrokenPipeError:
        pass
    except Error as exc:
        reply(exc.status, {"detail":str(exc)})
    except FileExistsError:
        reply(409, {"detail":"That name already exists. Nothing was overwritten."})
    except (BlockingIOError, FileNotFoundError):
        reply(409, {"detail":"Rendering or file change in progress. Try again shortly."})
    except (OSError, ValueError, KeyError, TypeError):
        reply(409, {"detail":"Media storage unavailable or changed. Refresh and retry."})
