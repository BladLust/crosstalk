"""Run over ssh stdin on the inbox host. Nothing is installed on the remote machine.

The caller sends the inbox path and the receipt label with every request."""
import datetime
import fcntl
import hashlib
import json
import os
import re
import stat
import sys


def fingerprint(lines):
    return hashlib.sha256(b"\n".join(lines)).hexdigest()


def transact(req, path=None):
    path = path or req["path"]
    op = req["op"]
    tag = req["label"]
    receipt = re.compile(rb"^\[agent:" + re.escape(tag.encode()) + rb":[0-9a-f]{12}:(received|done)\] ")
    reply = op in ("received", "done")
    flags = (os.O_RDWR | os.O_APPEND) if reply else os.O_RDONLY
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if reply else fcntl.LOCK_SH)
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_uid != os.getuid():
            raise ValueError("Unexpected mailbox type, link count or owner")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read()
        current = os.fstat(fd)
        if (current.st_mtime_ns, current.st_size) != (before.st_mtime_ns, len(raw)):
            raise RuntimeError("File changed during read; check again")
        lines = [line.strip() for line in raw.splitlines()
                 if line.strip() and not receipt.match(line)]
        ver = {"sha": fingerprint(lines), "n": len(lines)}
        result = {"version": ver, "mtime_ns": current.st_mtime_ns}
        if op == "read":
            base = req["base"]
            prefix = lines[:base["n"]]
            appended = fingerprint(prefix) == base["sha"]
            batch = lines[len(prefix):] if appended else lines
            result.update(mode="append" if appended else "edited",
                          lines=[s.decode("utf-8", "replace") for s in batch])
        elif reply:
            ticket = req["ticket"]
            note = req["note"].strip()
            if not re.fullmatch("[0-9a-f]{12}", ticket) or not note or len(note.splitlines()) != 1:
                raise ValueError("Expected ticket and a single non-empty line")
            mark = f"[agent:{tag}:{ticket}:{op}] ".encode()
            if not any(line.startswith(mark) for line in raw.splitlines()):
                ts = datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")
                label = "收到" if op == "received" else "处理结束"
                lf = b"\n" if raw and not raw.endswith(b"\n") else b""
                data = lf + mark + f"{ts} {label}：{note}\n".encode()
                if os.write(fd, data) != len(data):
                    raise OSError("Short write")
                os.fsync(fd)
        elif op != "scan":
            raise ValueError("Unknown operation")
        if not os.path.samestat(current, os.lstat(path)):
            raise RuntimeError("Mailbox replaced during operation")
        return result
    finally:
        os.close(fd)


if __name__ == "__main__":
    print(json.dumps(transact(json.load(sys.stdin))))
