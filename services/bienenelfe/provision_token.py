"""Provision one service secret at its final path; never print or overwrite it."""
import os, secrets, stat
from pathlib import Path
assert os.geteuid()==0
root=Path("/srv/b1-ai-hub/data/bienenelfe")
assert root.resolve()==root and root.stat().st_uid==0
d=root/"private"
d.mkdir(mode=0o700,exist_ok=True)
assert d.resolve()==d and d.stat().st_uid==0
f=d/"runtime_token"
if not f.exists():
    with os.fdopen(os.open(f,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o400),"w") as out:
        out.write(secrets.token_urlsafe(48)+"\n")
        out.flush()
        os.fchown(out.fileno(),0,999)
        os.fchmod(out.fileno(),0o440)
        os.fsync(out.fileno())
v=f.lstat()
assert stat.S_ISREG(v.st_mode) and v.st_size>=48 and v.st_uid==0 and v.st_gid==999 and stat.S_IMODE(v.st_mode)==0o440
os.chown(d,0,999)
os.chmod(d,0o710)
print("Private service credential ready")
