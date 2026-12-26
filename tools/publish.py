#!/usr/bin/env python3
"""Publish what a project's release script put into public/downloads.

  tools/publish.py <product> [<product> ...] [--dry-run]
  tools/publish.py --all [--dry-run]
  tools/publish.py --check          compare catalog.json with the releases on GitHub

A product is a folder of public/downloads (superassist, supercam, iot ...); `superprinter` is the files directly in
public/downloads and the folder superprinter-android.

Order, so that a client never reads about a file that is not there: every new installer is uploaded to a GitHub
release first, then the manifests and catalog.json are pushed in one commit. An uploaded file is never replaced: the
same name with other bytes goes to a release of its own (-r2, -r3 ...). Needs git and gh, signed in with write access.
"""
import argparse, hashlib, json, pathlib, re, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parent.parent
BASE = ROOT / "public" / "downloads"
REPO = "Goodneo-Solutions/superroute-downloads"
SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


def die(message):
    sys.exit(f"error: {message}")


def run(*args, ok=False, **kw):
    r = subprocess.run(args, cwd=ROOT, text=True, capture_output=True, **kw)
    if r.returncode and not ok:
        die(f"{' '.join(args[:4])}: {(r.stderr or r.stdout).strip()}")
    return r


def is_text(path):
    return path.suffix in (".json", ".sig") or path.name == "SHA256SUMS.txt"


def product_of(rel):
    head = rel.split("/")[0]
    return "superprinter" if "/" not in rel or head == "superprinter-android" else head


def local_files(product):
    out = {}
    for path in sorted(BASE.rglob("*")):
        if path.is_file() and path.name != ".DS_Store":
            rel = path.relative_to(BASE).as_posix()
            if product_of(rel) == product:
                if not all(SAFE.match(part) for part in rel.split("/")):
                    die(f"{rel}: a name may only have letters, digits and . _ + -")
                out[rel] = path
    return out


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def references(texts):
    """What the manifests say about installers: path -> (sha256 or None, version or None)."""
    out = {}
    for rel, body in texts.items():
        if not rel.endswith(".json"):
            continue
        folder = rel.rsplit("/", 1)[0] + "/" if "/" in rel else ""

        def walk(node, version):
            if isinstance(node, list):
                for one in node:
                    walk(one, version)
            if not isinstance(node, dict):
                return
            version = node.get("versionName") or node.get("version") or version
            sha = node.get("sha256") if isinstance(node.get("sha256"), str) else None
            for key in ("url", "apkUrl", "file", "script"):
                value = node.get(key)
                if isinstance(value, str) and value:
                    path = value.split("/downloads/", 1)[1] if "/downloads/" in value else folder + value
                    known = out.get(path)
                    out[path] = (sha if key != "script" else None, str(version) if version else None)
                    if known and known[0] and not out[path][0]:
                        out[path] = known
            for value in node.values():
                if isinstance(value, (dict, list)):
                    walk(value, version)

        walk(json.loads(body), None)
    return out


def load(text):
    return json.loads(text) if text else {"schema": 1, "repository": REPO, "files": {}, "texts": {}}


def newest(versions):
    return max(versions, key=lambda v: [int(n) for n in re.findall(r"\d+", v)] or [0], default=None)


def release_for(tag, title):
    if run("gh", "release", "view", tag, "-R", REPO, "--json", "tagName", ok=True).returncode:
        run("gh", "release", "create", tag, "-R", REPO, "--title", title, "--notes",
            "Installers of this version. Checksums: SHA256SUMS.txt and catalog.json in the repository.", "--latest=false")


def assets(tag):
    r = run("gh", "release", "view", tag, "-R", REPO, "--json", "assets", ok=True)
    return {} if r.returncode else {a["name"]: a for a in json.loads(r.stdout)["assets"]}


def upload(job):
    path, tag, sha = job
    for attempt in range(1, 4):
        r = run("gh", "release", "upload", tag, str(path), "-R", REPO, *(["--clobber"] if attempt > 1 else []), ok=True)
        if r.returncode == 0:
            break
        if attempt == 3:
            raise RuntimeError(f"{path.name}: {r.stderr.strip()}")
        time.sleep(5 * attempt)
    print(f"  uploaded {path.name} -> {tag}", flush=True)


def plan(products, catalog):
    files, texts, jobs, seen = {}, {}, [], {}
    for product in products:
        local = local_files(product)
        if not local:
            die(f"nothing in public/downloads for {product}")
        mine = {rel: path.read_text("utf-8") for rel, path in local.items() if is_text(path)}
        refs = references(mine)
        said_versions = [v for _, v in refs.values() if v]
        # A file no manifest names (an installer beside its update build) has the version most of the product has.
        fallback = newest([v for v in said_versions if said_versions.count(v) == max(map(said_versions.count, said_versions))])
        for rel, path in local.items():
            if is_text(path):
                continue
            sha = digest(path)
            said = refs.get(rel, (None, None))
            if said[0] and said[0].lower() != sha:
                die(f"{rel}: its manifest names another file (sha256 {said[0][:12]}, the file is {sha[:12]})")
            old = catalog["files"].get(rel)
            if old and old["sha256"] == sha:
                continue
            inside = re.search(r"-(\d+\.\d+\.\d+)[.\-]", path.name)
            version = said[1] or (inside and inside.group(1)) or fallback
            if not version:
                die(f"{rel}: no manifest names its version")
            base, n = f"{product}-{version}", 1
            while True:
                tag = base if n == 1 else f"{base}-r{n}"
                if tag not in seen:
                    seen[tag] = assets(tag)
                there = seen[tag].get(path.name)
                if there is None or there.get("digest") == f"sha256:{sha}":
                    break
                n += 1
            if there is None:
                jobs.append((path, tag, sha))
            seen[tag][path.name] = {"digest": f"sha256:{sha}"}
            files[rel] = {"tag": tag, "sha256": sha, "size": path.stat().st_size, "version": version,
                          "published_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        for rel, (sha, _) in refs.items():
            known = files.get(rel) or catalog["files"].get(rel)
            if not known:
                die(f"{rel}: a manifest names it, but it is neither here nor published")
            if sha and known["sha256"] != sha.lower():
                die(f"{rel}: the published file is not the one its manifest names")
        texts.update(mine)
    return files, texts, jobs


def merge(catalog, files, texts, products):
    catalog["files"].update(files)
    for rel in [r for r in catalog["texts"] if product_of(r) in products and r not in texts]:
        del catalog["texts"][rel]
    catalog["texts"].update(texts)
    catalog["files"] = dict(sorted(catalog["files"].items()))
    catalog["texts"] = dict(sorted(catalog["texts"].items()))
    return json.dumps(catalog, indent=1, ensure_ascii=False) + "\n"


def check():
    run("git", "fetch", "-q", "origin", "main")
    catalog, bad = load(run("git", "show", "origin/main:catalog.json").stdout), 0
    by_tag = {}
    for rel, one in catalog["files"].items():
        by_tag.setdefault(one["tag"], []).append((rel, one))
    with ThreadPoolExecutor(6) as pool:
        for (tag, rows), there in zip(by_tag.items(), pool.map(assets, by_tag)):
            for rel, one in rows:
                asset = there.get(rel.rsplit("/", 1)[-1])
                if not asset or asset["size"] != one["size"] or asset.get("digest") != "sha256:" + one["sha256"]:
                    bad += 1
                    print(f"  WRONG {rel} ({tag})")
    for rel, (sha, _) in references(catalog["texts"]).items():
        if rel not in catalog["files"] or (sha and catalog["files"][rel]["sha256"] != sha.lower()):
            bad += 1
            print(f"  WRONG {rel} (manifest)")
    print(f"{len(catalog['files'])} files, {len(by_tag)} releases, {len(catalog['texts'])} manifests, {bad} wrong")
    sys.exit(1 if bad else 0)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("products", nargs="*")
    p.add_argument("--all", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    if a.check:
        check()
    products = a.products
    if a.all:
        products = sorted({product_of(f.relative_to(BASE).as_posix()) for f in BASE.rglob("*") if f.is_file() and f.name != ".DS_Store"})
    if not products:
        p.error("name a product, or --all")

    run("git", "fetch", "-q", "origin", "main", ok=True)
    remote = run("git", "show", "origin/main:catalog.json", ok=True)
    files, texts, jobs = plan(products, load(remote.stdout if remote.returncode == 0 else ""))
    print(f"{', '.join(products)}: {len(jobs)} files to upload, {sum(j[0].stat().st_size for j in jobs) / 1e6:.0f} MB", flush=True)
    for path, tag, _ in jobs:
        print(f"  {tag}  {path.relative_to(BASE)}")
    if a.dry_run:
        return
    for tag in sorted({j[1] for j in jobs}):
        release_for(tag, tag)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(upload, sorted(jobs, key=lambda j: -j[0].stat().st_size)))
    for tag in {j[1] for j in jobs}:
        there = assets(tag)
        for path, _, sha in [j for j in jobs if j[1] == tag]:
            if there.get(path.name, {}).get("digest") != f"sha256:{sha}":
                die(f"{path.name}: GitHub holds other bytes than the local file")

    # The commit is made on top of the newest remote state in a worktree of its own, so a product published from
    # another machine at the same time is kept, and the working copy is left alone.
    for _ in range(5):
        run("git", "fetch", "-q", "origin", "main")
        with tempfile.TemporaryDirectory() as tmp:
            tree = pathlib.Path(tmp) / "t"
            run("git", "worktree", "add", "-q", "--detach", str(tree), "origin/main")
            try:
                now = tree / "catalog.json"
                body = merge(load(now.read_text("utf-8") if now.exists() else ""), files, texts, products)
                now.write_text(body, "utf-8")
                for rel, text in texts.items():
                    to = tree / "public" / "downloads" / rel
                    to.parent.mkdir(parents=True, exist_ok=True)
                    to.write_text(text, "utf-8")
                run("git", "-C", str(tree), "add", "-A")
                if not run("git", "-C", str(tree), "status", "--porcelain").stdout:
                    print("nothing changed")
                    return
                title = ", ".join(sorted({f["tag"] for f in files.values()})) or f"{', '.join(products)}: manifests"
                run("git", "-C", str(tree), "commit", "-qm", f"Publish {title}"[:200])
                pushed = run("git", "-C", str(tree), "push", "-q", "origin", "HEAD:main", ok=True).returncode == 0
            finally:
                run("git", "worktree", "remove", "--force", str(tree), ok=True)
        if pushed:
            run("git", "fetch", "-q", "origin", "main")
            # This checkout follows, its installers and manifests untouched.
            if run("git", "branch", "--show-current").stdout.strip() == "main" and run("git", "merge-base", "--is-ancestor", "main", "origin/main", ok=True).returncode == 0:
                run("git", "reset", "-q", "origin/main", ok=True)
                run("git", "checkout", "-q", "--", "catalog.json", ok=True)
            print("published; the download center shows it within a few minutes")
            return
        time.sleep(2)
    die("the catalogue could not be pushed; run it again")


if __name__ == "__main__":
    main()
