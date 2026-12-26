#!/usr/bin/env python3
"""Re-apply local customizations onto the upstream ruleset_geodata run.yml.

Used by .github/workflows/sync.yml after a hard reset to upstream.
Idempotent.  Exits non-zero (loud failure) instead of producing a build with
empty version variables.

Two customizations:
  1. domain-list-custom source -> our fork (Yofk/domain-list-custom)
  2. sing-box rule-set version table source:
     upstream's 4 `echo "singbox_*_version=$(curl ... | awk ...)"` lines pipe
     curl straight into awk, so a dead URL is invisible - the env vars become
     empty and the build dies much later with
     `invalid character ',' ... row 2, column 14`.
     We keep upstream's choice of URL (it moved twice in 2026-12) but wrap the
     extraction in a guard that fails fast when no `* N:` table is served.
     If upstream's URL is dead at sync time we fall back to the official
     SagerNet docs repo, and if that is dead too we go red here.
"""
import pathlib
import re
import subprocess
import sys
import time

NEW_DOC_URL = (
    "https://raw.githubusercontent.com/SagerNet/sing-box.sagernet.org/main/"
    "content/docs/configuration/rule-set/source-format.mdx"
)

MARKER = "版本表取自 sing-box 官方文档源仓库"


def version_block(url: str) -> str:
    return """          # 版本表取自 sing-box 官方文档源仓库（upstream 的地址失效时由 .sync/apply-custom.py 接管）
          _sf="$(curl -fsSL %s)"
          _ver="$(grep -E '^\\* [0-9]+: ' <<<"$_sf")"
          if [ -z "$_ver" ]; then
            echo "ERROR: no rule-set version table found in %s" >&2
            exit 1
          fi
          echo "singbox_core_latest_version=$(tail -n 1 <<<"$_ver" | sed -n 's/.*\\([0-9]\\+\\.[0-9]\\+\\.[0-9]\\+\\).*/\\1/p')" >> "${GITHUB_ENV}"
          echo "singbox_core_compatible_version=$(tail -n 2 <<<"$_ver" | head -n 1 | sed -n 's/.*\\([0-9]\\+\\.[0-9]\\+\\.[0-9]\\+\\).*/\\1/p')" >> "${GITHUB_ENV}"
          echo "singbox_rules_latest_version=$(tail -n 1 <<<"$_ver" | sed -n 's/^\\* \\([0-9]\\+\\):.*/\\1/p')" >> "${GITHUB_ENV}"
          echo "singbox_rules_compatible_version=$(tail -n 2 <<<"$_ver" | head -n 1 | sed -n 's/^\\* \\([0-9]\\+\\):.*/\\1/p')" >> "${GITHUB_ENV}"
""" % (url, url)


# 上游那 4 行 `echo "singbox_*_version=$(...)" >> "${GITHUB_ENV}"`
VERSION_LINE_RE = re.compile(
    r'^[ \t]*echo "singbox_(?:core|rules)_(?:latest|compatible)_version=.*\$\{GITHUB_ENV\}"[ \t]*$',
    re.M,
)
DOC_URL_RE = re.compile(r'https://raw\.githubusercontent\.com/[^\s"\'|)]+source-format\.[a-z]+')
ENTRY_RE = re.compile(r'^\* (\d+): sing-box (\d+\.\d+\.\d+)', re.M)


def fetch_version_table(url: str) -> bool:
    """URL 是否真能给出可用的 `* N: sing-box X.Y.Z` 版本表。

    raw.githubusercontent 会偶发 404/503，所以失败要重试几次再下结论，
    否则会把上游健康的地址误判成死的。
    """
    for attempt in range(1, 4):
        try:
            r = subprocess.run(
                ["curl", "-fsSL", "--max-time", "60", url],
                capture_output=True, text=True,
            )
        except FileNotFoundError:
            sys.stderr.write("ERROR: curl not available, cannot verify %s\n" % url)
            return False
        entries = ENTRY_RE.findall(r.stdout) if r.returncode == 0 else []
        if len(entries) >= 2:
            print("version table OK (%d entries) from %s" % (len(entries), url))
            return True
        print("  attempt %d: rc=%d entries=%d  %s" % (attempt, r.returncode, len(entries), url))
        time.sleep(3 * attempt)
    return False


def pick_url(text: str, matches) -> str:
    """上游那 4 行引用的地址，健康就沿用；否则退回官方文档源仓库。"""
    urls = sorted(set(DOC_URL_RE.findall("\n".join(m.group(0) for m in matches))))
    if not urls:
        print("upstream version lines carry no docs URL, falling back to SagerNet docs")
    for url in urls:
        if fetch_version_table(url):
            return url
        print("upstream sing-box docs URL is dead: %s" % url)
    if fetch_version_table(NEW_DOC_URL):
        return NEW_DOC_URL
    sys.stderr.write(
        "ERROR: neither upstream's nor our sing-box docs URL serves a version "
        "table, refusing to build with empty versions\n"
    )
    sys.exit(1)


def patch_version_source(text: str) -> str:
    if MARKER in text:
        current = DOC_URL_RE.search(text)
        url = current.group(0) if current else None
        if url and fetch_version_table(url):
            print("sing-box version source already guarded; nothing to do")
            return text
        new_url = NEW_DOC_URL if fetch_version_table(NEW_DOC_URL) else None
        if not new_url:
            sys.stderr.write(
                "ERROR: all sing-box docs URLs dead, refusing to build with "
                "empty versions\n"
            )
            sys.exit(1)
        return DOC_URL_RE.sub(new_url, text)

    matches = list(VERSION_LINE_RE.finditer(text))
    if len(matches) != 4:
        sys.stderr.write(
            "ERROR: expected 4 singbox_*_version lines in run.yml, found %d - "
            "upstream rewrote the version-extraction step, re-check manually\n"
            % len(matches)
        )
        sys.exit(1)

    url = pick_url(text, matches)
    return text[: matches[0].start()] + version_block(url) + text[matches[-1].end() + 1 :]


def patch_custom_sources(text: str) -> str:
    if "github.com/Yofk/domain-list-custom/releases/download/domains" in text:
        print("custom sources already present; nothing to do")
        return text

    old_url = (
        "domains_download_url=https://github.com/DustinWin/domain-list-custom/"
        "releases/download/domains"
    )
    new_url = (
        "domains_download_url=https://github.com/Yofk/domain-list-custom/"
        "releases/download/domains"
    )
    if text.count(old_url) != 1:
        sys.stderr.write("ERROR: anchor not found exactly once: %s\n" % old_url)
        sys.exit(1)

    old_repo = "repository: DustinWin/domain-list-custom\n"
    new_repo = "repository: Yofk/domain-list-custom\n"
    if text.count(old_repo) != 1:
        sys.stderr.write("ERROR: anchor not found exactly once: %r\n" % old_repo)
        sys.exit(1)

    return text.replace(old_url, new_url).replace(old_repo, new_repo)


path = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".github/workflows/run.yml")
text = path.read_text(encoding="utf-8")
text = patch_custom_sources(text)
text = patch_version_source(text)
path.write_text(text, encoding="utf-8")
print("customizations applied to %s" % path)
