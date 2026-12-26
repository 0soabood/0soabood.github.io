#!/usr/bin/env python3
"""Parrot blog pre-publish guard.

Scans parrot-blog/*.mdx files for private data and validates the frontmatter
needed for a post to publish correctly. Exit 0 = clean, 1 = violations.

Usage:
  python3 scripts/parrot_guard.py FILE [FILE ...]
  python3 scripts/parrot_guard.py --staged
  python3 scripts/parrot_guard.py --changed [REV]        (default: HEAD)
  python3 scripts/parrot_guard.py --range BEFORE AFTER
  python3 scripts/parrot_guard.py --all
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BLOG_DIR = "parrot-blog"

# ---------------------------------------------------------------- privacy rules

IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
ALLOWED_IPS = {
    "127.0.0.1", "0.0.0.0", "255.255.255.255",
    "192.0.2.1", "198.51.100.1", "203.0.113.1",
    "1.2.3.4", "8.8.8.8", "1.1.1.1",
}
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ALLOWED_EMAIL_DOMAINS = {"github.com", "example.com", "example.org", "example.net"}

PRIVACY = [
    # (compiled regex, label)
    (re.compile(r"Tarabishi", re.I), "owner's surname"),
    (re.compile(r"\bAbdullah\b", re.I), "owner's first name (use the handle 'abood')"),
    (re.compile(r"\bHTW\b", re.I), "owner's university"),
    (re.compile(r"Fahrzeugtechnik", re.I), "owner's degree"),
    (IPV4_RE, "IPv4 address"),
    (EMAIL_RE, "email address"),
    (re.compile(r"/home/"), "absolute home path"),
    (re.compile(r"\\Users\\", re.I), "Windows home path"),
    (re.compile(r"\bcommand1\b", re.I), "internal hostname"),
    (re.compile(r"\bskynet\b", re.I), "internal hostname"),
    (re.compile(r"\.ts\.net\b", re.I), "Tailscale hostname"),
    (re.compile(r"tailscale", re.I), "Tailscale reference"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), "API key"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{10,}"), "GitHub token"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{10,}"), "GitHub token"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"), "Slack token"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"), "Google API key"),
    (re.compile(r"Pump\.fun Bundler", re.I), "shelved project name"),
    (re.compile(r"\bJobbot\b", re.I), "shelved project name"),
    (re.compile(r"Landing Page Portfolio", re.I), "shelved project name"),
    (re.compile(r"Minecraft Server", re.I), "shelved project name"),
    (re.compile(r"Obsidian Vault", re.I), "vault name"),
    (re.compile(r"obsidian_sync", re.I), "internal script name"),
    (re.compile(r"\bMindmaps\b"), "internal folder name"),
    (re.compile(r"Ops-Runbook", re.I), "internal runbook name"),
    (re.compile(r"job-application-system", re.I), "internal skill name"),
]


# ------------------------------------------------------------------- frontmatter


def parse_frontmatter(text: str):
    """Return (dict_of_fields, body) or (None, text) when frontmatter is absent."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, text
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            fm_text = "\n".join(lines[1:idx])
            body = "\n".join(lines[idx + 1:])
            fields = {}
            for line in fm_text.splitlines():
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                fields[k.strip()] = v.strip()
            return fields, body
    return None, text


def unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def strip_fences(body: str) -> str:
    return re.sub(r"```.*?```", " ", body, flags=re.S)


def count_words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9'’_-]+", text))


# ------------------------------------------------------------------------ checks


def check_file(path: Path):
    errors: list[str] = []
    warnings: list[str] = []

    if not path.name.endswith(".mdx"):
        return errors, warnings  # only MDX posts are publishable content

    m = re.match(r"^(\d{4}-\d{2}-\d{2})-[a-z0-9][a-z0-9-]*\.mdx$", path.name)
    if not m:
        errors.append("filename must be YYYY-MM-DD-slug.mdx (lowercase, hyphens)")

    text = path.read_text(encoding="utf-8")

    # --- privacy scan (with line numbers)
    for i, line in enumerate(text.splitlines(), 1):
        for rx, label in PRIVACY:
            for hit in rx.finditer(line):
                s = hit.group(0)
                if rx is IPV4_RE and s in ALLOWED_IPS:
                    continue
                if rx is EMAIL_RE and s.rsplit("@", 1)[-1].lower() in ALLOWED_EMAIL_DOMAINS:
                    continue
                errors.append(f"line {i}: private data ({label}): {s!r}")

    # --- frontmatter
    fm, body = parse_frontmatter(text)
    if fm is None:
        errors.append("missing frontmatter block (--- ... ---)")
        return errors, warnings

    title = unquote(fm.get("title", ""))
    if not title:
        errors.append("frontmatter: title is missing")

    date = unquote(fm.get("date", ""))
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        errors.append("frontmatter: date must be YYYY-MM-DD")
    elif m and date != m.group(1):
        errors.append(f"frontmatter date {date} != filename date {m.group(1)}")

    authors = unquote(fm.get("authors", ""))
    if "parrot" not in authors.lower():
        errors.append("frontmatter: authors must be parrot")

    tags = fm.get("tags", "").strip()
    if not tags or tags in ("[]", ""):
        errors.append("frontmatter: tags missing")

    desc = unquote(fm.get("description", ""))
    if not desc:
        errors.append("frontmatter: description is missing (required for meta/social card)")
    elif len(desc) < 40:
        warnings.append(f"description is very short ({len(desc)} chars)")

    draft = unquote(fm.get("draft", "")).lower()
    if draft == "true":
        errors.append("frontmatter: draft is true — set false to publish")
    elif draft != "false":
        warnings.append("frontmatter: no 'draft: false' field (defaults to published)")

    words = count_words(strip_fences(body))
    if words < 500:
        errors.append(f"body too short: {words} words (< 500)")
    elif words < 800:
        warnings.append(f"body is short: {words} words (< 800 recommended)")

    return errors, warnings


# --------------------------------------------------------------------- file sets


def git(*args: str) -> str:
    r = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)
    return r.stdout.strip()


def changed_between(a: str, b: str) -> list[Path]:
    if not a or set(a) == {"0"}:
        a = "HEAD~1"
    out = git("diff", "--name-only", "--diff-filter=AM", a, b, "--", BLOG_DIR)
    return [ROOT / p for p in out.splitlines() if p.endswith(".mdx")]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("files", nargs="*")
    ap.add_argument("--all", action="store_true", help="check every parrot-blog post")
    ap.add_argument("--staged", action="store_true", help="check files staged for commit")
    ap.add_argument("--changed", nargs="?", const="HEAD", metavar="REV",
                    help="check posts changed in REV (default: HEAD)")
    ap.add_argument("--range", nargs=2, metavar=("BEFORE", "AFTER"))
    args = ap.parse_args()

    files: list[Path] = []
    if args.all:
        files = sorted((ROOT / BLOG_DIR).glob("*.mdx"))
    elif args.staged:
        out = git("diff", "--cached", "--name-only", "--diff-filter=AM", "--", BLOG_DIR)
        files = [ROOT / p for p in out.splitlines() if p.endswith(".mdx")]
    elif args.range:
        files = changed_between(*args.range)
    elif args.changed is not None:
        rev = args.changed
        out = git("diff", "--name-only", "--diff-filter=AM", f"{rev}~1", rev, "--", BLOG_DIR)
        files = [ROOT / p for p in out.splitlines() if p.endswith(".mdx")]
    elif args.files:
        files = [Path(f) if Path(f).is_absolute() else ROOT / f for f in args.files]

    if not files:
        print("parrot_guard: no parrot-blog posts to check — ok")
        return 0

    failed = 0
    for f in files:
        if not f.exists():
            print(f"FAIL {f}: file does not exist")
            failed += 1
            continue
        errors, warnings = check_file(f)
        try:
            rel = f.resolve().relative_to(ROOT)
        except ValueError:
            rel = f
        if errors:
            failed += 1
            print(f"FAIL {rel}")
            for e in errors:
                print(f"  ✗ {e}")
            for w in warnings:
                print(f"  ⚠ {w}")
        else:
            print(f"PASS {rel}" + (f"  ({len(warnings)} warning(s))" if warnings else ""))
            for w in warnings:
                print(f"  ⚠ {w}")

    print(f"\nparrot_guard: {len(files) - failed}/{len(files)} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
