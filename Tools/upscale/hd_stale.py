"""hd_stale.py - after a game update: find HD pictures whose original art changed, retire them, queue the redo.

    python hd_stale.py mark <old game folder> [--dry-run]
        Compares every picture that has an HD file (Mods/hd_sprites_mod/...@2/@4) with the same picture in the old
        game's archives (images1/2.rpa, scripts.rpa), pixel by pixel.  For each one whose art changed:
          * its @2/@4 files are moved (not deleted) from the HD mod and from game/ to Upscale/stale_<old install folder>/
            -> every batch tool sees them as "not made" and renders them again from the NEW art
          * the name goes into sets/stale.txt (kept for good), character pictures also into sets/pending.txt
        Resumable: pictures already retired are skipped.  Report: Upscale/stale_<old install folder>/report.txt
    python hd_stale.py write
        Writes Mods/hd_sprites_mod/hd_stale.rpy: the names in sets/stale.txt that have no HD file yet.  The HD mod
        skips HD files of those names, so players with an older HD pack see the game's new art, not the old upscale.
        build_modpack.py runs this on every build, so a re-rendered picture leaves the list by itself.
"""
import argparse
import io
import os
import pickle
import shutil
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
GAME = os.path.normpath(os.path.join(WS, "..", "game"))
MOD = os.path.join(WS, "Mods", "hd_sprites_mod")
SETS = os.path.join(HERE, "sets")
STALE = os.path.join(SETS, "stale.txt")
PENDING = os.path.join(SETS, "pending.txt")
OUT_RPY = os.path.join(MOD, "hd_stale.rpy")
ARCHIVES = ("images1.rpa", "images2.rpa", "scripts.rpa")
EXTS = (".png", ".webp", ".jpg", ".jpeg")
TINY_LEVEL, TINY_PIXELS = 8, 20          # differences up to 8 colour levels, or fewer than 20 pixels: re-encoding noise


def rpa_index(path):
    with open(path, "rb") as f:
        head = f.readline().split()
        off, key = int(head[1], 16), int(head[2], 16)
        f.seek(off)
        idx = pickle.loads(zlib.decompress(f.read()), encoding="bytes")
    out = {}
    for name, parts in idx.items():
        n = name.decode("utf8") if isinstance(name, bytes) else name
        p = parts[0]
        pre = p[2] if len(p) > 2 else b""
        out[n] = (path, p[0] ^ key, p[1] ^ key, pre if isinstance(pre, bytes) else pre.encode("latin1"))
    return out


def rpa_read(entry):
    path, off, ln, pre = entry
    with open(path, "rb") as f:
        f.seek(off)
        return pre + f.read(ln - len(pre))


def pictures(game_dir):
    idx = {}
    for a in ARCHIVES:
        p = os.path.join(game_dir, a)
        if os.path.exists(p):
            idx.update(rpa_index(p))
    return {k: v for k, v in idx.items() if k.lower().endswith(EXTS)}


def hd_files(name):
    base, ext = os.path.splitext(name)
    return [f"{base}@{s}{ext}" for s in (2, 4)]


def read_list(path):
    if not os.path.exists(path):
        return []
    return [ln.strip() for ln in open(path, encoding="utf8") if ln.strip()]


def append_list(path, names):
    have = set(read_list(path))
    new = [n for n in names if n not in have]
    if new:
        with open(path, "a", encoding="utf8") as f:
            f.writelines(n + "\n" for n in new)
    return len(new)


def art_changed(a_bytes, b_bytes):
    from PIL import Image, ImageChops
    a = Image.open(io.BytesIO(a_bytes)).convert("RGBA")
    b = Image.open(io.BytesIO(b_bytes)).convert("RGBA")
    if a.size != b.size:
        return f"size {a.size} -> {b.size}"
    d = ImageChops.difference(a, b)
    if d.getbbox() is None:
        return ""
    hist = d.convert("L").histogram()
    top = max(i for i, v in enumerate(hist) if v)
    n = sum(hist[TINY_LEVEL + 1:])
    if top <= TINY_LEVEL or n < TINY_PIXELS:
        return ""
    return f"{n} pixels differ (max {top}) in {d.getbbox()}"


def old_label(game_dir):
    """name of the old install's folder (script_version.txt holds the Ren'Py version, not the game's)"""
    return os.path.basename(os.path.dirname(os.path.abspath(game_dir))) or "old"


def mark(old_dir, dry):
    old, new = pictures(old_dir), pictures(GAME)
    have_hd = [k for k in new if all(os.path.exists(os.path.join(MOD, h)) for h in hd_files(k)[:1])]
    dest = os.path.join(WS, "Upscale", "stale_" + old_label(old_dir))
    report, changed, failed = [], [], 0
    for k in sorted(have_hd):
        if k not in old:
            continue
        try:
            a, b = rpa_read(old[k]), rpa_read(new[k])
            why = "" if a == b else art_changed(a, b)
        except Exception as e:  # noqa: BLE001  one bad file never stops the run
            failed += 1
            report.append(f"FAILED {k} {e!r}")
            continue
        if why:
            changed.append(k)
            report.append(f"CHANGED {k}  {why}")
    moved = 0
    if not dry:
        os.makedirs(dest, exist_ok=True)
        for k in changed:
            for h in hd_files(k):
                for root in (MOD, GAME):
                    src = os.path.join(root, h)
                    if os.path.exists(src):
                        dst = os.path.join(dest, "mod" if root == MOD else "game", h)
                        os.makedirs(os.path.dirname(dst), exist_ok=True)
                        shutil.move(src, dst)
                        moved += 1
        append_list(STALE, changed)
        append_list(PENDING, [k for k in changed if k.startswith("images/CHAR/")])
        with open(os.path.join(dest, "report.txt"), "w", encoding="utf8") as f:
            f.write("\n".join(report) + "\n")
        write()
    print(f"{len(have_hd)} pictures with HD checked, {len(changed)} changed art, {moved} files moved to {dest}, "
          f"{failed} failed{' (dry run)' if dry else ''}")
    return changed


def write():
    """the names in sets/stale.txt that have no HD file again yet -> hd_stale.rpy (read by hd_sprites.rpy)"""
    names = [n for n in read_list(STALE) if not os.path.exists(os.path.join(MOD, hd_files(n)[0]))]
    keys = sorted({n.removeprefix("images/") for n in names})
    lines = ["# written by Tools/upscale/hd_stale.py - do not edit",
             "# pictures whose art changed in a game update and whose HD file is not made again yet: their old HD",
             "# file (from an older HD pack) is skipped, so the game's new picture is shown",
             "init -5 python:",
             "    APEX_HD_STALE = frozenset(["]
    lines += [f"        {k.lower()!r}," for k in keys]
    lines += ["    ])", ""]
    with open(OUT_RPY, "w", encoding="utf8", newline="\n") as f:
        f.write("\n".join(lines))
    return len(keys)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("mark")
    m.add_argument("old_game", help="the OLD game's game folder (with images1.rpa ...)")
    m.add_argument("--dry-run", action="store_true")
    sub.add_parser("write")
    a = ap.parse_args()
    if a.cmd == "mark":
        if not os.path.exists(os.path.join(a.old_game, "images1.rpa")):
            sys.exit(f"no images1.rpa in {a.old_game}")
        mark(a.old_game, a.dry_run)
    else:
        print(f"{write()} stale pictures listed in {OUT_RPY}")


if __name__ == "__main__":
    main()
