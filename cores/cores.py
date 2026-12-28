#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The soft cores: Verilog generated on demand from manifest.json, and checked against it (README.md here).

    cores.py build [NAME ...] [--out DIR] [--fresh]   what is not in the cache yet is generated and checked; --out: copies of the files
                                                      --fresh: generate even so, from empty build directories
    cores.py path NAME [--no-build]                   where the cache has the file the SoC uses
    cores.py raw NAME [--no-build]                    the generator's own text, which is what proof/ is about, on stdout
    cores.py known FILE                               is FILE the generator's text of a core in the manifest? prints its name
    cores.py check                                    the cache against the manifest; generates nothing
    cores.py update NAME ...                          generate, and write the new hashes into the manifest

The cache: SDRSOC_CORES_CACHE, default build/ beside this file; several checkouts can share one. Messages go to stderr.
Exit status: 0 good; 1 something differs from the manifest, or FILE is unknown; 3 a core is not in the cache; 2 anything else.
Building needs git, a JDK and sbt, and the network the first time.
"""
import argparse, fcntl, getpass, hashlib, json, os, re, shutil, socket, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
MANIFEST = HERE / "manifest.json"
CACHE = Path(os.environ.get("SDRSOC_CORES_CACHE") or HERE / "build").resolve()
MASK = "_zz_CsrPlugin_csrMapping_readDataInit <= 32'h"
DIFFERENT, ERROR, NOT_BUILT = 1, 2, 3


def say(*a): print(*a, file=sys.stderr, flush=True)
def stop(code, text): say(text); raise SystemExit(code)
def manifest(): return json.loads(MANIFEST.read_text())
def sha(data): return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()
def raw_path(core): return CACHE / core["generated_sha256"] / "generated.v"
def file_path(core): return CACHE / core["generated_sha256"] / (core["module"] + ".v")
def good(p, h): return p.is_file() and sha(p.read_bytes()) == h
def entry(m, name): return m["cores"].get(name) or stop(ERROR, f"{name}: no such core; there are {', '.join(m['cores'])}")


def put(p, text):
    """whole or not at all: others may be reading the cache"""
    p.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=p.parent, delete=False) as f: f.write(text)
    os.chmod(f.name, 0o644); os.replace(f.name, p)


def final(raw, core):
    """The generator's text in the form the SoC uses. `wrap`: the module renamed, and the port list of the full core put around it.
    `rename`: the modules renamed, so that several cores fit in one design, and the interrupt array's mask (CSR 0xBC0) reset to all
    ones, so that mie.MEIE alone gates the external line."""
    m = core["module"]
    if core["form"] == "wrap":
        return re.sub(r"^module VexRiscv \(", f"module {m}_core (", raw, flags=re.M) + (HERE / "wrapper.v").read_text().replace("@V@", m)
    t = re.sub(r"\b(InstructionCache|DataCache)\b", m + r"_\1", re.sub(r"^module VexRiscv \(", f"module {m} (", raw, flags=re.M))
    return t.replace(MASK + "00000000;", MASK + "ffffffff;")


MARKS = (r"\b\d{4}[-./]\d\d?[-./]\d\d?\b", r"\b\d\d?:\d\d:\d\d\b",             # a date, a time
         r"(?<![\w/*])~?(?:/[\w.+-]+){2,}", r"\b[A-Za-z]:\\")                  # a path


def circumstances(text, spinal, private=()):
    """What a text says about the day, the machine or the directory it was generated in: a list of complaints. The header has its two lines
    and no more, and no comment has a date, a time, a path or a word of `private`. A hash alone would only say that something differs."""
    lines = text.splitlines(); n = next((i for i, l in enumerate(lines) if not l.startswith("//")), len(lines))
    want = rf"// Generator : SpinalHDL v{re.escape(spinal)} +git head : [0-9a-f]{{40}}", r"// Component : VexRiscv"
    bad = [f"header line {i + 1}: {l}" for i, l in enumerate(lines[:n]) if i >= len(want) or not re.fullmatch(want[i], l)]
    if n < len(want): bad.append(f"a header of {n} lines, not {len(want)}")
    marks = MARKS + tuple(rf"\b{re.escape(w)}\b" for w in private if len(w) > 2)
    for i, l in enumerate(lines[n:], n + 1):
        c = re.search(r"//(.*)|/\*(.*)", l)
        if c and any(re.search(m, c[1] or c[2] or "") for m in marks): bad.append(f"comment in line {i}: {c[0]}")
    return bad


def asked_for():
    """the versions that the build files of gen/ name"""
    b = (HERE / "gen/build.sbt").read_text()
    return {"sbt": re.search(r"sbt\.version=(\S+)", (HERE / "gen/project/build.properties").read_text())[1],
            "scala": re.search(r'scalaVersion := "([^"]+)"', b)[1], "spinalhdl": re.search(r'spinalVersion = "([^"]+)"', b)[1]}


def run_generator(m, commit, names, fresh):
    """name -> text; the versions of the tools, as the generator saw them; where the texts are"""
    d = CACHE / "work" / commit[:12]; out, vex = d / "out", d / "VexRiscv"
    if fresh: shutil.rmtree(d, ignore_errors=True)
    for x in "out", "src": shutil.rmtree(d / x, ignore_errors=True)
    shutil.copytree(HERE / "gen", d, dirs_exist_ok=True); out.mkdir(); vex.mkdir(exist_ok=True)
    # SpinalHDL writes the commit of the git repository it runs in into the header: keep git from finding one around the cache
    env = dict(os.environ, GIT_CEILING_DIRECTORIES=str(d.parent))
    def git(*a, **k): return subprocess.run(["git", "-C", str(vex), *a], env=env, **k)
    git("init", "-q", check=True)
    if git("cat-file", "-e", commit + "^{commit}", stderr=subprocess.DEVNULL).returncode: git("fetch", "-q", "--depth", "1", m["vexriscv"], commit, check=True)
    git("checkout", "-q", "--detach", commit, check=True)
    if git("status", "--porcelain", "--untracked-files=no", check=True, capture_output=True).stdout.strip(): stop(ERROR, f"{vex}: has local changes")
    args = " ".join(n + ":" + ",".join(f"{k}={str(v).lower()}" for k, v in m["cores"][n]["options"].items()) for n in names)
    say(f"generating {', '.join(names)} from VexRiscv {commit[:12]}; log: {d / 'sbt.log'}")
    with open(d / "sbt.log", "w") as f:
        try: r = subprocess.run(["sbt", f"runMain vexriscv.GenCores {out} {args}"], cwd=d, env=env, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL).returncode
        except FileNotFoundError: stop(ERROR, "sbt is not on PATH (README.md)")
    log = (d / "sbt.log").read_text(errors="replace")
    if r: stop(ERROR, f"{log[-3000:]}\nsbt failed: {d / 'sbt.log'}")
    return {n: (out / f"{n}.v").read_text() for n in names}, dict(re.findall(r"TOOL (\w+) (\S+)", log)), out


def build(names, fresh=False, update=False):
    m = manifest(); names = names or list(m["cores"])
    for n in names: entry(m, n)
    d = {k: v for k, v in asked_for().items() if m["tools"][k] != v}
    if d: stop(ERROR, f"gen/ asks for {d}, but manifest.json names {m['tools']}: make them agree")
    CACHE.mkdir(parents=True, exist_ok=True); bad = 0
    with open(CACHE / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        todo = [n for n in names if fresh or update or not good(raw_path(m["cores"][n]), m["cores"][n]["generated_sha256"])]
        for commit in sorted({m["cores"][n]["vexriscv"] for n in todo}):
            texts, found, out = run_generator(m, commit, [n for n in todo if m["cores"][n]["vexriscv"] == commit], fresh)
            for n, t in texts.items():
                core = m["cores"][n]; why = circumstances(t, m["tools"]["spinalhdl"], (socket.gethostname(), getpass.getuser()))
                if update and not why: core["generated_sha256"], core["sha256"] = sha(t), sha(final(t, core))
                if not why and sha(t) == core["generated_sha256"]: put(raw_path(core), t); continue
                bad += 1; say(f"{n}: NOT the core of the manifest; not put into the cache\n  sha256    {sha(t)}\n  manifest  {core['generated_sha256']}\n  the text  {out / (n + '.v')}")
                for w in why: say(f"  depends on where or when it was generated: {w}")
                for k in sorted({*found, *m["tools"]}): say(f"  {k:9s} found {found.get(k, '?')}, manifest {m['tools'].get(k, 'does not say')}")
        for n in names:                                            # made from the cached text: a new wrapper.v needs no sbt
            core = m["cores"][n]
            if not good(raw_path(core), core["generated_sha256"]) or good(file_path(core), core["sha256"]): continue
            f = final(raw_path(core).read_text(), core)
            if sha(f) == core["sha256"]: put(file_path(core), f)
            else: bad += 1; say(f"{n}: the generated text is right, but cores.py and wrapper.v make another file of it\n  sha256    {sha(f)}\n  manifest  {core['sha256']}")
        if bad: raise SystemExit(DIFFERENT)
        if update: MANIFEST.write_text(json.dumps(m, indent=2) + "\n")
    return m


def one(name, no_build):
    core = entry(manifest(), name)
    if good(raw_path(core), core["generated_sha256"]) and good(file_path(core), core["sha256"]): return core
    if no_build: stop(NOT_BUILT, f"{name}: not in the cache {CACHE} (cores.py build {name})")
    return build([name])["cores"][name]


def check():
    states = []
    for n, core in manifest()["cores"].items():
        ps = (raw_path(core), core["generated_sha256"]), (file_path(core), core["sha256"])
        wrong = [str(p) for p, h in ps if p.exists() and not good(p, h)]; missing = [p for p, _ in ps if not p.exists()]
        states.append(DIFFERENT if wrong else NOT_BUILT if missing else 0)
        print(f"{n:11s} {'DIFFERENT from the manifest: ' + ', '.join(wrong) if wrong else 'not built yet' if missing else 'ok'}")
    if NOT_BUILT in states: say(f"not every core is in the cache {CACHE}; `cores.py build` generates them")
    return DIFFERENT if DIFFERENT in states else max(states)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); sub = ap.add_subparsers(dest="what", required=True)
    b = sub.add_parser("build"); b.add_argument("names", nargs="*"); b.add_argument("--out", type=Path); b.add_argument("--fresh", action="store_true")
    for w in "path", "raw": p = sub.add_parser(w); p.add_argument("name"); p.add_argument("--no-build", action="store_true")
    sub.add_parser("known").add_argument("file"); sub.add_parser("check"); sub.add_parser("update").add_argument("names", nargs="+")
    a = ap.parse_args()
    if a.what == "check": return check()
    if a.what == "raw": sys.stdout.write(raw_path(one(a.name, a.no_build)).read_text()); return 0
    if a.what == "path": print(file_path(one(a.name, a.no_build))); return 0
    if a.what == "known":
        h = sha(Path(a.file).read_bytes()); hit = [n for n, c in manifest()["cores"].items() if c["generated_sha256"] == h]
        if not hit: stop(DIFFERENT, f"{a.file} (sha256 {h}) is not the generated text of any core in the manifest")
        print(hit[0]); return 0
    m = build(a.names, a.what == "build" and a.fresh, a.what == "update")
    for n in a.names or m["cores"]:
        core = m["cores"][n]; p = file_path(core)
        if a.what == "build" and a.out: a.out.mkdir(parents=True, exist_ok=True); p = Path(shutil.copyfile(p, a.out / p.name))
        print(f"{n:11s} {core['sha256']}  {p}")
    return 0


if __name__ == "__main__": sys.exit(main())
