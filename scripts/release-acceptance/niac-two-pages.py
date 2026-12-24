"""Does each NIAC start on a run history cut to bbolt's first two pages?

usage: niac-two-pages.py HISTORY NAME=PROGRAM...
"""
import mmap, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path

history, programs = str(Path(sys.argv[1]).resolve()), [a.split("=", 1) for a in sys.argv[2:]]
root = Path(tempfile.mkdtemp())
whole = root / "whole.db"
for n in range(5):
    subprocess.run([history, str(whole), f"run {n}"], check=True)
data = whole.read_bytes()
print("page", mmap.PAGESIZE, "whole", len(data))
cut = root / "cut.db"
cut.write_bytes(data[:2 * mmap.PAGESIZE])
port = 18600
for name, program in programs:
    if os.name == "nt" and program.startswith("/"):  # as Git Bash writes it
        program = f"{program[1]}:{program[2:]}"
    for kind, source in (("whole", whole), ("two pages", cut)):
        port += 20
        home = root / f"{name}-{kind}".replace(" ", "-")
        home.mkdir()
        db = home / "niac.db"
        shutil.copyfile(source, db)
        keep = {k: v for k, v in os.environ.items() if not k.startswith("NIAC_")}
        keep |= {"HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(home), "LOCALAPPDATA": str(home), "XDG_CONFIG_HOME": str(home)}
        log = home / "out.txt"
        with log.open("wb") as out:
            p = subprocess.Popen([program, "daemon", "--storage", str(db), "--listen", f"127.0.0.1:{port}", "--cert-dir", str(home / "certs")],
                                 cwd=home, env=keep, stdout=out, stderr=subprocess.STDOUT)
            try:
                code = p.wait(12)
                state = f"ended with {code}"
            except subprocess.TimeoutExpired:
                state = "still running after 12 s"
                p.terminate()
                p.wait(20)
        text = log.read_text(errors="replace")
        words = ("panic", "fatal error", "unexpected fault", "assertion", "run history", "Error", "listening", "8445")
        print(f"\n== {name}, {kind}: {state}")
        for line in [x for x in text.splitlines() if any(w in x for w in words)][:6]:
            print("  ", line[:300])
        if kind == "whole":
            print("   last lines:", *text.splitlines()[-8:], sep="\n     ")
        after = db.read_bytes()
        print("   file afterwards:", len(after), "bytes,", "unchanged" if after == source.read_bytes() else "changed")
        time.sleep(1)
