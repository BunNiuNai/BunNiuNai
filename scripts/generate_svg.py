#!/usr/bin/env python3
"""Generate the self-hosted SVG cards for the BunNiuNai GitHub profile.

Only the Python standard library is used. Data comes from:

* GitHub REST API: profile, repositories, language bytes, search counts.
* GitHub public contribution calendar HTML: streak + heatmap data.

The contribution parser understands GitHub's current tooltip-based markup as
well as the older ``data-count`` attributes. If GitHub changes its markup
again, the script fails loudly instead of overwriting good cards with zeros.
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

USERNAME = "BunNiuNai"
TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
API_ROOT = "https://api.github.com"
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent.parent / "svg"
SHANGHAI_TZ = timezone(timedelta(hours=8))

# ---------------------------------------------------------------------------
# Theme
# ---------------------------------------------------------------------------

FONT = "'Segoe UI', 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans SC', Arial, sans-serif"
TEXT = "#F8FAFC"
MUTED = "#94A3B8"
FAINT = "#64748B"

LANGUAGE_COLORS = {
    "Go": "#00ADD8",
    "Python": "#4B8BBE",
    "C++": "#60A5FA",
    "Vue": "#42B883",
    "PowerShell": "#818CF8",
    "TypeScript": "#3B82F6",
    "Java": "#F59E0B",
    "JavaScript": "#F7DF1E",
    "C": "#94A3B8",
    "HTML": "#E34F26",
    "CSS": "#1572B6",
    "Shell": "#89E051",
    "Batchfile": "#C1F12E",
    "Rust": "#DEA584",
    "Jupyter Notebook": "#DA5B0B",
    "C#": "#A78BFA",
    "CMake": "#60A5FA",
}
TOOL_COLORS = {"Git": "#F05032", "VS Code": "#3B82F6"}
HEAT_COLORS = ["#1B2438", "#312E81", "#4338CA", "#6366F1", "#A5B4FC"]


# ---------------------------------------------------------------------------
# Data collection
# ---------------------------------------------------------------------------


def _drop_none(values: dict) -> dict:
    result = {}
    for key, value in values.items():
        if value is None:
            continue
        result[key] = str(value)
    return result


class _ContributionHTMLParser(HTMLParser):
    """Extract contribution cells and their tooltip texts from GitHub HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cells: dict[str, dict[str, str]] = {}
        self.tips: dict[str, str] = {}
        self._tip_key: str | None = None
        self._tip_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = _drop_none(dict(attrs))
        if tag == "td" and "data-date" in attributes:
            if "data-level" in attributes or "data-count" in attributes:
                key = attributes.get("id") or f"{attributes['data-date']}::{len(self.cells)}"
                self.cells[key] = attributes
        elif tag == "tool-tip":
            key = attributes.get("for") or attributes.get("data-for")
            if key:
                self._tip_key = key
                self._tip_parts = []

    def handle_data(self, data: str) -> None:
        if self._tip_key is not None:
            self._tip_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "tool-tip" and self._tip_key is not None:
            text = " ".join("".join(self._tip_parts).split())
            self.tips[self._tip_key] = text
            self._tip_key = None
            self._tip_parts = []


def _count_from_text(value: str | None) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+", text):
        return int(text)
    # Current GitHub markup: "No contributions on ..." / "3 contributions on ..."
    match = re.match(r"^(No|\d+)\s+contributions?\b", text, re.IGNORECASE)
    if match:
        number = match.group(1)
        return 0 if number.lower() == "no" else int(number)
    return None


@dataclass
class ContributionCalendar:
    """A GitHub contribution calendar (usually the past 53 weeks)."""

    days: dict[date, int]
    levels: dict[date, int]


def parse_contributions(html_text: str) -> ContributionCalendar:
    """Parse the public GitHub contributions page into ``date -> count``.

    Raises ``ValueError`` if the markup is empty or no longer understood, so
    that a GitHub redesign cannot silently turn every card into zeros.
    """

    parser = _ContributionHTMLParser()
    parser.feed(html_text)
    parser.close()

    if not parser.cells:
        raise ValueError("No contribution cells found in GitHub HTML (markup may have changed)")

    days: dict[date, int] = {}
    levels: dict[date, int] = {}
    unresolved: list[str] = []

    for key, cell in parser.cells.items():
        try:
            day = date.fromisoformat(cell["data-date"])
        except ValueError:
            continue

        # Prefer the explicit count attribute (legacy markup), then the text of
        # the matching tooltip (current markup). data-level alone is only a
        # quantized hint, so it is used for heatmap intensity, never as count.
        count = _count_from_text(cell.get("data-count"))
        if count is None:
            count = _count_from_text(cell.get("data-tooltip"))
        if count is None:
            count = _count_from_text(parser.tips.get(key))
        if count is None:
            unresolved.append(f"{cell['data-date']}:{parser.tips.get(key, '')[:60]!r}")
            continue

        days[day] = count
        level = cell.get("data-level")
        if level is not None and str(level).strip().isdigit():
            levels[day] = max(0, min(int(level), 4))

    if unresolved:
        sample = "; ".join(unresolved[:3])
        raise ValueError(f"Could not read contribution count for {len(unresolved)} day(s): {sample}")
    if not days:
        raise ValueError("Contribution calendar contained no valid dates")
    return ContributionCalendar(days=days, levels=levels)


def streak_stats(days: dict[date, int]) -> tuple[int, int, int]:
    """Return ``(current_streak, longest_streak, total_contributions)``.

    A current streak counts backwards from the latest active day and stays
    alive when the latest active day is yesterday (today may not be over yet).
    The calendar's last date is treated as "today" because GitHub renders the
    calendar in the viewer's (our Chinese) timezone.
    """

    if not days:
        return 0, 0, 0

    ordered = sorted(days)
    total = sum(max(0, count) for count in days.values())

    longest = 0
    running = 0
    previous: date | None = None
    for day in ordered:
        if days[day] > 0:
            running = running + 1 if previous is not None and day == previous + timedelta(days=1) else 1
            longest = max(longest, running)
            previous = day
        else:
            running = 0
            previous = None

    last_active = max((day for day, count in days.items() if count > 0), default=None)
    current = 0
    if last_active is not None:
        calendar_end = ordered[-1]
        if last_active in (calendar_end, calendar_end - timedelta(days=1)):
            cursor = last_active
            while days.get(cursor, 0) > 0:
                current += 1
                cursor -= timedelta(days=1)

    return current, longest, total


def build_headers(accept: str = "application/vnd.github+json") -> dict[str, str]:
    headers = {
        "Accept": accept,
        "User-Agent": f"{USERNAME}-profile-readme",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    return headers


def _retryable(exc: urllib.error.HTTPError) -> bool:
    if exc.code in (429, 500, 502, 503, 504):
        return True
    return exc.code == 403 and bool(exc.headers.get("Retry-After"))


def _retry_delay(exc: urllib.error.HTTPError, attempt: int) -> float:
    retry_after = exc.headers.get("Retry-After") if exc.headers else None
    if retry_after:
        try:
            return min(float(retry_after), 20.0)
        except ValueError:
            pass
    return 1.5 * (attempt + 1)


def api_get(url: str, *, headers: dict[str, str] | None = None, retries: int = 3) -> object:
    """GET a GitHub API endpoint, retrying transient errors only."""

    last_error: Exception | None = None
    for attempt in range(retries):
        request = urllib.request.Request(url, headers=headers or build_headers())
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            last_error = RuntimeError(f"GitHub API returned HTTP {exc.code} for {url}: {detail}")
            if not _retryable(exc) or attempt == retries - 1:
                raise last_error from exc
            time.sleep(_retry_delay(exc, attempt))
        except (urllib.error.URLError, TimeoutError, ConnectionResetError) as exc:
            last_error = RuntimeError(f"Could not reach {url}: {exc}")
            if attempt == retries - 1:
                raise last_error from exc
            time.sleep(1.5 * (attempt + 1))
    assert last_error is not None
    raise last_error


def fetch_user() -> dict:
    return api_get(f"{API_ROOT}/users/{USERNAME}")  # type: ignore[return-value]


def fetch_repos() -> list[dict]:
    repos: list[dict] = []
    page = 1
    while True:
        data = api_get(
            f"{API_ROOT}/users/{USERNAME}/repos?per_page=100&page={page}&type=owner&sort=updated"
        )
        if not data:
            break
        assert isinstance(data, list)
        repos.extend(data)
        if len(data) < 100:
            break
        page += 1
    return repos


def fetch_language_bytes(repos: list[dict]) -> dict[str, int]:
    """Sum real code bytes per language across original (non-fork) repos."""

    totals: dict[str, int] = {}
    for repo in repos:
        if repo.get("fork"):
            continue
        url = repo.get("languages_url")
        if not url:
            continue
        data = api_get(url)
        if not isinstance(data, dict):
            continue
        for language, byte_count in data.items():
            if isinstance(byte_count, (int, float)) and byte_count > 0:
                totals[str(language)] = totals.get(str(language), 0) + int(byte_count)
    return totals


def search_count(query: str) -> int:
    url = f"{API_ROOT}/search/issues?q={urllib.parse.quote(query)}&per_page=1"
    data = api_get(url)
    return int(data.get("total_count", 0))  # type: ignore[union-attr]


def search_commits_count() -> int:
    url = f"{API_ROOT}/search/commits?q={urllib.parse.quote(f'author:{USERNAME}')}&per_page=1"
    data = api_get(url)
    return int(data.get("total_count", 0))  # type: ignore[union-attr]


def fetch_contributions_calendar() -> ContributionCalendar:
    url = f"https://github.com/users/{USERNAME}/contributions"
    headers = {
        "User-Agent": f"{USERNAME}-profile-readme",
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-US,en;q=0.9",
    }
    last_error: Exception | None = None
    for attempt in range(2):
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                html = response.read().decode("utf-8", "replace")
            return parse_contributions(html)
        except (urllib.error.URLError, TimeoutError, ConnectionResetError) as exc:
            last_error = exc
            if attempt == 0:
                time.sleep(1.5)
    raise RuntimeError(f"Could not fetch contributions page {url}: {last_error}") from last_error


# ---------------------------------------------------------------------------
# SVG helpers
# ---------------------------------------------------------------------------


def esc(value: object) -> str:
    return html_lib.escape(str(value), quote=True)


def svg_text(
    x: float,
    y: float,
    content: str,
    *,
    size: float = 12,
    fill: str = TEXT,
    weight: int = 400,
    anchor: str = "start",
    letter_spacing: float | None = None,
    opacity: float | None = None,
    family: str = FONT,
) -> str:
    attrs = (
        f'x="{x}" y="{y}" font-family="{family}" font-size="{size}" '
        f'font-weight="{weight}" fill="{fill}"'
    )
    if anchor != "start":
        attrs += f' text-anchor="{anchor}"'
    if letter_spacing is not None:
        attrs += f' letter-spacing="{letter_spacing}"'
    if opacity is not None:
        attrs += f' opacity="{opacity}"'
    return f"<text {attrs}>{content}</text>"


def _card_defs(width: int, height: int, rx: int = 20, accent_a: str = "#818CF8", accent_b: str = "#22D3EE") -> str:
    return f'''    <linearGradient id="cardBg" x1="0" y1="0" x2="{width}" y2="{height}" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#101A33"/>
      <stop offset="0.55" stop-color="#0B1326"/>
      <stop offset="1" stop-color="#0A1120"/>
    </linearGradient>
    <linearGradient id="cardStroke" x1="0" y1="0" x2="{width}" y2="{height}" gradientUnits="userSpaceOnUse">
      <stop stop-color="{accent_a}" stop-opacity="0.55"/>
      <stop offset="0.45" stop-color="#334155" stop-opacity="0.65"/>
      <stop offset="1" stop-color="{accent_b}" stop-opacity="0.35"/>
    </linearGradient>
    <filter id="cardBlur" x="-80%" y="-80%" width="260%" height="260%">
      <feGaussianBlur stdDeviation="32"/>
    </filter>
    <clipPath id="cardClip"><rect width="{width}" height="{height}" rx="{rx}"/></clipPath>
'''


def _card_frame(
    width: int,
    height: int,
    glows: tuple[tuple[float, float, float, str, float], ...],
    rx: int = 20,
) -> str:
    parts = [f'<g clip-path="url(#cardClip)">\n', f'  <rect width="{width}" height="{height}" fill="url(#cardBg)"/>\n']
    for cx, cy, radius, color, opacity in glows:
        parts.append(
            f'  <circle cx="{cx}" cy="{cy}" r="{radius}" fill="{color}" opacity="{opacity}" filter="url(#cardBlur)"/>\n'
        )
    parts.append("</g>\n")
    parts.append(
        f'<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="{rx - 0.5}" fill="none" '
        f'stroke="url(#cardStroke)" stroke-width="1"/>\n'
    )
    return "".join(parts)


def _doc(width: int, height: int, title: str, defs: str, body: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'fill="none" role="img" aria-labelledby="svgTitle">\n'
        f'  <title id="svgTitle">{esc(title)}</title>\n'
        f"  <defs>\n{defs}  </defs>\n{body}</svg>\n"
    )


def icon(name: str, x: float, y: float, size: float, color: str) -> str:
    """Small hand-drawn vector icons (24 x 24 viewBox, no external assets)."""

    stroke = f'fill="none" stroke="{color}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"'
    shapes = {
        "star": f'<path d="M12 2.8l2.9 5.9 6.5.95-4.7 4.58 1.11 6.47L12 17.6l-5.81 2.65 1.11-6.47L2.6 9.65l6.5-.95L12 2.8z" {stroke}/>',
        "activity": f'<path d="M2 12h4l3-7 4 14 3-7h6" {stroke}/>',
        "commit": f'<circle cx="12" cy="12" r="3.2" {stroke}/><path d="M2.5 12h6.3M15.2 12h6.3" {stroke}/>',
        "pr": (
            f'<circle cx="6" cy="5" r="2.4" {stroke}/><circle cx="6" cy="19" r="2.4" {stroke}/>'
            f'<circle cx="18" cy="19" r="2.4" {stroke}/><path d="M6 7.4v9.2M18 16.6V9a3 3 0 0 0-3-3h-3.2'
            f'M14 3.8 11.8 6l2.2 2.2" {stroke}/>'
        ),
        "issue": f'<circle cx="12" cy="12" r="9" {stroke}/><path d="M12 7.5v5.5" {stroke}/><circle cx="12" cy="16.5" r="1" fill="{color}" stroke="none"/>',
        "repo": f'<path d="M4 6.5A2.5 2.5 0 0 1 6.5 4H20v15H6.5A2.5 2.5 0 0 0 4 21.5z" {stroke}/><path d="M4 19a2.5 2.5 0 0 1 2.5-2.5H20" {stroke}/>',
        "users": (
            f'<circle cx="9" cy="8" r="3.2" {stroke}/><path d="M2.5 20v-1a5 5 0 0 1 5-5h3a5 5 0 0 1 5 5v1" {stroke}/>'
            f'<path d="M16 5.2a3.2 3.2 0 0 1 0 6.1M21.5 20v-1a5 5 0 0 0-3.8-4.8" {stroke}/>'
        ),
        "flame": f'<path d="M12.7 2.4c.4 2.9 2 4.6 3.5 6.5 1.4 1.7 2.2 3.4 2.2 5.5a6.4 6.4 0 1 1-12.8 0c0-2 .9-3.8 2.4-5.4.5 1.2 1.2 2.1 2.1 2.7.1-3.2.9-6.3 2.6-9.3z" fill="{color}" stroke="none"/>',
        "trophy": f'<path d="M7 4h10v4a5 5 0 0 1-10 0V4zM7 6H4v1.5A3.5 3.5 0 0 0 7.5 11M17 6h3v1.5A3.5 3.5 0 0 1 16.5 11M12 13v5M8 21h8M8 18h8" {stroke}/>',
        "sparkles": (
            f'<path d="M11 3l1.8 5.2L18 10l-5.2 1.8L11 17l-1.8-5.2L4 10l5.2-1.8L11 3z" {stroke}/>'
            f'<path d="M19 14l.9 2.6L22.5 18l-2.6.9L19 21.5l-.9-2.6L15.5 18l2.6-1.4L19 14z" {stroke}/>'
        ),
        "code": f'<path d="M8 6l-6 6 6 6M16 6l6 6-6 6" {stroke}/>',
    }
    scale = size / 24.0
    return f'<g transform="translate({x} {y}) scale({scale:.4f})">{shapes[name]}</g>'


def _icon_tile(name: str, x: float, y: float, size: float, accent: str) -> str:
    radius = size * 0.32
    return (
        f'<rect x="{x}" y="{y}" width="{size}" height="{size}" rx="{radius}" fill="{accent}" fill-opacity="0.16" '
        f'stroke="{accent}" stroke-opacity="0.38" stroke-width="1"/>'
        + icon(name, x + size * 0.23, y + size * 0.23, size * 0.54, accent)
    )


def _live_pill(x: float, y: float, width: float = 78) -> str:
    return (
        f'<g>\n'
        f'  <rect x="{x}" y="{y}" width="{width}" height="24" rx="12" fill="#FFFFFF" fill-opacity="0.045" '
        f'stroke="#FFFFFF" stroke-opacity="0.09" stroke-width="1"/>\n'
        f'  <circle cx="{x + 13}" cy="{y + 12}" r="2.8" fill="#34D399">'
        f'<animate attributeName="opacity" values="1;0.35;1" dur="2.8s" repeatCount="indefinite"/></circle>\n'
        f'  <text x="{x + 21}" y="{y + 15.8}" font-family="{FONT}" font-size="10" font-weight="500" fill="{MUTED}">自动更新</text>\n'
        f'</g>\n'
    )


def _lang_color(language: str) -> str:
    return LANGUAGE_COLORS.get(language, "#A78BFA")


# ---------------------------------------------------------------------------
# Data model used by the card generators
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProfileStats:
    followers: int
    public_repos: int
    total_stars: int
    commits: int
    merged_prs: int
    issues: int
    current_streak: int
    longest_streak: int
    total_contributions: int


# ---------------------------------------------------------------------------
# Cards
# ---------------------------------------------------------------------------


def generate_stats_svg(stats: ProfileStats) -> str:
    width, height = 420, 264
    defs = _card_defs(width, height)
    body = _card_frame(
        width,
        height,
        glows=((360, 8, 84, "#6366F1", 0.32), (18, 252, 86, "#8B5CF6", 0.16)),
    )
    body += _icon_tile("activity", 24, 22, 34, "#818CF8")
    body += svg_text(68, 44.5, "GitHub 统计", size=18, weight=700)
    body += _live_pill(width - 24 - 78, 27)

    tiles = [
        ("star", "星标总数", stats.total_stars, "#FBBF24"),
        ("commit", "提交总数", stats.commits, "#818CF8"),
        ("pr", "合并 PR", stats.merged_prs, "#22D3EE"),
        ("issue", "Issue 数", stats.issues, "#F472B6"),
        ("repo", "公开仓库", stats.public_repos, "#34D399"),
        ("users", "关注者", stats.followers, "#C084FC"),
    ]
    for index, (icon_name, label, value, color) in enumerate(tiles):
        x = 24 + (index % 2) * 192
        y = 68 + (index // 2) * 63
        body += (
            f'<rect x="{x}" y="{y}" width="180" height="54" rx="12" fill="{color}" fill-opacity="0.07" '
            f'stroke="{color}" stroke-opacity="0.22" stroke-width="1"/>\n'
        )
        body += icon(icon_name, x + 13, y + 16, 22, color)
        body += svg_text(x + 43, y + 21, esc(label), size=11.5, fill=MUTED, weight=500)
        body += svg_text(x + 43, y + 43, f"{value:,}", size=22, fill=TEXT, weight=700)

    return _doc(width, height, "GitHub 统计概览", defs, body)


def generate_top_langs_svg(languages: dict[str, int]) -> str:
    width, height = 420, 264
    defs = _card_defs(width, height, accent_a="#22D3EE", accent_b="#818CF8")
    body = _card_frame(
        width,
        height,
        glows=((360, 12, 86, "#0EA5E9", 0.25), (30, 260, 86, "#6366F1", 0.15)),
    )
    body += _icon_tile("code", 24, 22, 34, "#22D3EE")
    body += svg_text(68, 44.5, "常用语言", size=18, weight=700)
    body += svg_text(width - 24, 43, "按代码量统计", size=10.5, fill=FAINT, anchor="end")

    ranked = sorted(((name, int(value)) for name, value in languages.items() if value > 0), key=lambda kv: (-kv[1], kv[0]))
    total = sum(value for _, value in ranked)
    top_items = ranked[:6]

    if not top_items or total <= 0:
        body += svg_text(width / 2, 140, "暂无语言数据", size=13, fill=MUTED, anchor="middle")
        return _doc(width, height, "最常用编程语言", defs, body)

    max_value = top_items[0][1]
    y = 82.0
    for language, value in top_items:
        color = _lang_color(language)
        percent = value / total * 100
        bar_width = max(5.0, 372 * value / max_value)
        body += f'<circle cx="28" cy="{y - 4:.1f}" r="3.3" fill="{color}"/>\n'
        body += svg_text(40, y, esc(language), size=12.5, fill="#E2E8F0", weight=600)
        body += svg_text(width - 24, y, f"{percent:.1f}%", size=11.5, fill=MUTED, anchor="end")
        body += f'<rect x="24" y="{y + 8:.1f}" width="372" height="6" rx="3" fill="#1E293B"/>\n'
        body += f'<rect x="24" y="{y + 8:.1f}" width="{bar_width:.1f}" height="6" rx="3" fill="{color}"/>\n'
        y += 29

    return _doc(width, height, "最常用编程语言（按代码量统计）", defs, body)


def _derived_level(count: int, max_count: int) -> int:
    if count <= 0 or max_count <= 0:
        return 0
    ratio = count / max_count
    if ratio <= 0.18:
        return 1
    if ratio <= 0.38:
        return 2
    if ratio <= 0.65:
        return 3
    return 4


def generate_streak_svg(calendar: ContributionCalendar, stats: ProfileStats) -> str:
    width, height = 880, 180
    defs = _card_defs(width, height, accent_a="#818CF8", accent_b="#34D399")
    body = _card_frame(
        width,
        height,
        glows=((770, 176, 96, "#22D3EE", 0.2), (40, 8, 96, "#6366F1", 0.2)),
    )
    body += _icon_tile("flame", 28, 20, 34, "#FB923C")
    body += svg_text(72, 44.5, "贡献热力图", size=18, weight=700)
    body += svg_text(width - 28, 43, "过去一年 · GitHub 贡献活跃度", size=10.5, fill=FAINT, anchor="end")

    metrics = [
        (stats.current_streak, "天", "当前连续", "#A5B4FC"),
        (stats.longest_streak, "天", "最长连续", "#FBBF24"),
        (stats.total_contributions, "次", "近一年贡献", "#34D399"),
    ]
    for (value, unit, label, color), cx in zip(metrics, (72, 170, 268)):
        body += (
            f'<text x="{cx}" y="102" text-anchor="middle" font-family="{FONT}" font-size="28" font-weight="800" fill="{color}">'
            f'{value}<tspan dx="3" dy="-1" font-family="{FONT}" font-size="11" font-weight="600" fill="{MUTED}">{unit}</tspan></text>\n'
        )
        body += svg_text(cx, 125, label, size=11.5, fill=MUTED, anchor="middle", weight=500)
    body += f'<line x1="121" y1="80" x2="121" y2="130" stroke="#24304A" stroke-width="1"/>\n'
    body += f'<line x1="219" y1="80" x2="219" y2="130" stroke="#24304A" stroke-width="1"/>\n'
    body += svg_text(28, 157, "数据来源 · GitHub 贡献日历", size=9.5, fill=FAINT)

    ordered = sorted(calendar.days)
    if ordered:
        first, last = ordered[0], ordered[-1]
        start = first - timedelta(days=(first.weekday() + 1) % 7)  # Sunday of the first week
        columns = (last - start).days // 7 + 1
        heat_x, heat_y, heat_w = 332.0, 69.0, 528.0
        step = heat_w / max(columns, 1)
        cell = max(step - 2.0, 2.0)
        max_count = max(calendar.days.values())

        for month_day in ordered:
            if month_day.day != 1:
                continue
            column = (month_day - start).days // 7
            x = heat_x + column * step
            if x + 24 > heat_x + heat_w:
                continue
            body += svg_text(round(x, 1), 61, f"{month_day.month}月", size=8.5, fill=FAINT)

        for day in ordered:
            column = (day - start).days // 7
            row = (day.weekday() + 1) % 7
            level = calendar.levels.get(day)
            if level is None:
                level = _derived_level(calendar.days[day], max_count)
            fill = HEAT_COLORS[max(0, min(4, int(level)))]
            x = heat_x + column * step
            y = heat_y + row * step
            body += f'<rect x="{x:.2f}" y="{y:.2f}" width="{cell:.2f}" height="{cell:.2f}" rx="2.2" fill="{fill}"/>\n'

        legend_x = 780.0
        for index, color in enumerate(HEAT_COLORS):
            body += f'<rect x="{legend_x + index * 12:.1f}" y="148" width="8" height="8" rx="2" fill="{color}"/>\n'
        body += svg_text(774, 156, "少", size=9, fill=FAINT, anchor="end")
        body += svg_text(852, 156, "多", size=9, fill=FAINT, anchor="end")

    return _doc(width, height, "GitHub 贡献热力图与连续贡献天数", defs, body)


def generate_badges_svg(stats: ProfileStats) -> str:
    width, height = 880, 56
    defs = _card_defs(width, height, rx=16, accent_a="#818CF8", accent_b="#F472B6")
    body = _card_frame(width, height, glows=((90, 50, 80, "#6366F1", 0.2), (760, -10, 80, "#EC4899", 0.16)), rx=16)
    items = [
        ("关注者", stats.followers, "#A78BFA"),
        ("星标", stats.total_stars, "#FBBF24"),
        ("公开仓库", stats.public_repos, "#34D399"),
        ("近一年贡献", stats.total_contributions, "#818CF8"),
    ]
    for index, (label, value, color) in enumerate(items):
        start = index * 220
        body += f'<circle cx="{start + 30}" cy="28" r="3.5" fill="{color}"/>\n'
        body += svg_text(start + 44, 33.5, esc(label), size=12, fill=MUTED, weight=500)
        body += svg_text(start + 196, 33.5, f"{value:,}", size=15, fill=color, weight=700, anchor="end")
        if index < 3:
            body += f'<line x1="{start + 220}" y1="16" x2="{start + 220}" y2="40" stroke="#24304A" stroke-width="1"/>\n'
    return _doc(width, height, "GitHub 数据速览：关注者、星标、公开仓库、年度贡献", defs, body)


def _text_width(name: str) -> float:
    return sum(13.0 if ord(char) > 127 else 7.4 for char in name)


def generate_tech_stack_svg(languages: dict[str, int]) -> str:
    width, height = 880, 88
    defs = _card_defs(width, height, accent_a="#F472B6", accent_b="#22D3EE")
    body = _card_frame(width, height, glows=((120, 90, 86, "#EC4899", 0.16), (760, 0, 90, "#06B6D4", 0.18)))

    ranked = sorted(((name, int(value)) for name, value in languages.items() if value > 0), key=lambda kv: (-kv[1], kv[0]))
    chips: list[str] = [name for name, _ in ranked[:4]]
    for tool in TOOL_COLORS:
        if tool not in chips:
            chips.append(tool)
    chips = chips[:6]

    def chip_width(name: str) -> float:
        return _text_width(name) + 42.0

    # Keep the row comfortably inside the card even for unusually long names.
    while len(chips) > 1 and sum(chip_width(name) for name in chips) + 10 * (len(chips) - 1) > width - 48:
        chips.pop()

    total_width = sum(chip_width(name) for name in chips) + 10 * (len(chips) - 1) if chips else 0.0
    x = (width - total_width) / 2
    chip_height, chip_y = 34.0, 27.0
    for name in chips:
        color = TOOL_COLORS.get(name, _lang_color(name))
        w = chip_width(name)
        body += (
            f'<rect x="{x:.1f}" y="{chip_y}" width="{w:.1f}" height="{chip_height}" rx="17" fill="{color}" fill-opacity="0.11" '
            f'stroke="{color}" stroke-opacity="0.36" stroke-width="1"/>\n'
        )
        body += f'<circle cx="{x + 17:.1f}" cy="{chip_y + chip_height / 2:.1f}" r="3.4" fill="{color}"/>\n'
        body += svg_text(round(x + 28, 1), chip_y + 21.5, esc(name), size=13, fill="#E2E8F0", weight=600)
        x += w + 10

    return _doc(width, height, "技术栈", defs, body)


def generate_hero_svg() -> str:
    width, height = 880, 224
    defs = '''    <linearGradient id="heroBg" x1="0" y1="0" x2="880" y2="224" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#0A1024"/>
      <stop offset="0.5" stop-color="#10173A"/>
      <stop offset="1" stop-color="#1A1236"/>
    </linearGradient>
    <linearGradient id="cardStroke" x1="0" y1="0" x2="880" y2="224" gradientUnits="userSpaceOnUse">
      <stop stop-color="#818CF8" stop-opacity="0.65"/>
      <stop offset="0.5" stop-color="#334155" stop-opacity="0.5"/>
      <stop offset="1" stop-color="#F472B6" stop-opacity="0.55"/>
    </linearGradient>
    <linearGradient id="nameGrad" x1="56" y1="118" x2="410" y2="172" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#C7D2FE"/>
      <stop offset="0.45" stop-color="#F0ABFC"/>
      <stop offset="1" stop-color="#67E8F9"/>
    </linearGradient>
    <linearGradient id="orbGrad" x1="684" y1="58" x2="792" y2="166" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#6366F1"/>
      <stop offset="0.55" stop-color="#A855F7"/>
      <stop offset="1" stop-color="#EC4899"/>
    </linearGradient>
    <radialGradient id="orbGlow" cx="0.5" cy="0.5" r="0.5">
      <stop offset="0" stop-color="#818CF8" stop-opacity="0.5"/>
      <stop offset="1" stop-color="#818CF8" stop-opacity="0"/>
    </radialGradient>
    <filter id="heroBlur" x="-80%" y="-80%" width="260%" height="260%">
      <feGaussianBlur stdDeviation="52"/>
    </filter>
    <pattern id="dotGrid" width="18" height="18" patternUnits="userSpaceOnUse">
      <circle cx="1.5" cy="1.5" r="1.1" fill="#A5B4FC" fill-opacity="0.34"/>
    </pattern>
    <linearGradient id="dotFade" x1="56" y1="64" x2="430" y2="210" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#ffffff"/>
      <stop offset="0.7" stop-color="#8a8a8a"/>
      <stop offset="1" stop-color="#000000"/>
    </linearGradient>
    <mask id="dotMask" maskUnits="userSpaceOnUse" x="56" y="64" width="420" height="146">
      <rect x="56" y="64" width="420" height="146" fill="url(#dotFade)"/>
    </mask>
    <clipPath id="cardClip"><rect width="880" height="224" rx="24"/></clipPath>
    <clipPath id="tagClip">
      <rect x="52" y="184" width="124" height="24">
        <animate attributeName="width" values="0;124;124;124;0" keyTimes="0;0.16;0.82;0.98;1" dur="7s" repeatCount="indefinite"/>
      </rect>
    </clipPath>
'''
    body = '''<g clip-path="url(#cardClip)">
  <rect width="880" height="224" fill="url(#heroBg)"/>
  <circle cx="120" cy="-30" r="170" fill="#4F46E5" opacity="0.5" filter="url(#heroBlur)"/>
  <circle cx="770" cy="30" r="140" fill="#C026D3" opacity="0.3" filter="url(#heroBlur)"/>
  <circle cx="620" cy="250" r="130" fill="#06B6D4" opacity="0.22" filter="url(#heroBlur)"/>
  <rect x="56" y="64" width="420" height="146" fill="url(#dotGrid)" mask="url(#dotMask)"/>
  <circle cx="500" cy="54" r="2" fill="#A5B4FC" opacity="0.5"/>
  <circle cx="588" cy="38" r="1.5" fill="#F0ABFC" opacity="0.6"/>
  <circle cx="628" cy="70" r="1.8" fill="#67E8F9" opacity="0.55"/>
  <circle cx="480" cy="196" r="1.6" fill="#F9A8D4" opacity="0.5"/>
  <circle cx="840" cy="198" r="2" fill="#A5B4FC" opacity="0.45"/>
  <circle cx="652" cy="206" r="1.5" fill="#67E8F9" opacity="0.5"/>
  <circle cx="738" cy="112" r="96" fill="url(#orbGlow)"/>
  <circle cx="738" cy="112" r="77" fill="none" stroke="#A5B4FC" stroke-opacity="0.34" stroke-width="1.5" stroke-dasharray="3 9">
    <animateTransform attributeName="transform" type="rotate" from="0 738 112" to="360 738 112" dur="42s" repeatCount="indefinite"/>
  </circle>
  <circle cx="738" cy="112" r="63" fill="none" stroke="#FFFFFF" stroke-opacity="0.1" stroke-width="1"/>
  <circle cx="738" cy="112" r="54" fill="url(#orbGrad)" stroke="#FFFFFF" stroke-opacity="0.24" stroke-width="1"/>
  <ellipse cx="718" cy="86" rx="21" ry="9" fill="#FFFFFF" opacity="0.14" transform="rotate(-28 718 86)"/>
  <text x="738" y="130" text-anchor="middle" font-family="''' + esc(FONT) + '''" font-size="46" font-weight="800" letter-spacing="1" fill="#FFFFFF">BN</text>
  <circle cx="797" cy="49" r="4.5" fill="#FBBF24"><animate attributeName="opacity" values="1;0.4;1" dur="3s" repeatCount="indefinite"/></circle>
  <circle cx="664" cy="156" r="3.5" fill="#22D3EE"><animate attributeName="opacity" values="0.45;1;0.45" dur="2.6s" repeatCount="indefinite"/></circle>
  <circle cx="811" cy="154" r="2.8" fill="#F472B6"/>
  <rect x="56" y="36" width="142" height="28" rx="14" fill="#FFFFFF" fill-opacity="0.06" stroke="#FFFFFF" stroke-opacity="0.15" stroke-width="1"/>
  <circle cx="73" cy="50" r="3.2" fill="#34D399"><animate attributeName="opacity" values="1;0.3;1" dur="2.4s" repeatCount="indefinite"/></circle>
  <text x="84" y="54" font-family="''' + esc(FONT) + '''" font-size="10.5" font-weight="700" letter-spacing="1.9" fill="#C7D2FE">HELLO WORLD</text>
  <text x="56" y="108" font-family="''' + esc(FONT) + '''" font-size="27" font-weight="500" fill="#C7D2FE">Hi, I'm</text>
  <text x="54" y="168" font-family="''' + esc(FONT) + '''" font-size="62" font-weight="800" letter-spacing="-1.4" fill="url(#nameGrad)">BunNiuNai</text>
  <g clip-path="url(#tagClip)">
    <text x="56" y="200" font-family="''' + esc(FONT) + '''" font-size="16" font-weight="500" fill="#94A3B8" textLength="118" lengthAdjust="spacing">→ Hello World</text>
  </g>
  <rect x="180" y="186" width="2.4" height="17" rx="1.2" fill="#67E8F9">
    <animate attributeName="opacity" values="1;1;0;0;1" keyTimes="0;0.45;0.5;0.95;1" dur="1.05s" repeatCount="indefinite"/>
  </rect>
</g>
<rect x="0.5" y="0.5" width="879" height="223" rx="23.5" fill="none" stroke="url(#cardStroke)" stroke-width="1"/>
'''
    return _doc(width, height, "Hi, I'm BunNiuNai — Hello World", defs, body)


def generate_footer_svg(generated_on: date | None = None) -> str:
    width, height = 880, 92
    if generated_on is None:
        generated_on = datetime.now(SHANGHAI_TZ).date()
    extra = '''    <linearGradient id="footGrad" x1="300" y1="40" x2="580" y2="40" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#C7D2FE"/>
      <stop offset="0.5" stop-color="#F0ABFC"/>
      <stop offset="1" stop-color="#67E8F9"/>
    </linearGradient>
'''
    defs = _card_defs(width, height, accent_a="#A78BFA", accent_b="#F472B6") + extra
    body = _card_frame(width, height, glows=((90, 84, 82, "#6366F1", 0.2), (796, 0, 90, "#EC4899", 0.18)))
    body += svg_text(440, 43, "Thanks for stopping by", size=21, weight=700, fill="url(#footGrad)", anchor="middle", letter_spacing=0.3)
    body += icon("sparkles", 280, 27, 15, "#A5B4FC")
    body += icon("sparkles", 585, 27, 15, "#F0ABFC")
    date_label = f"{generated_on.year}-{generated_on.month:02d}-{generated_on.day:02d}"
    body += svg_text(440, 66, f"下次 commit 见 · 更新于 {date_label}", size=10.5, fill=MUTED, anchor="middle", letter_spacing=0.5)
    return _doc(width, height, "Thanks for stopping by", defs, body)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def run(output_dir: Path) -> list[str]:
    print("[1/5] Fetching user and repositories...")
    user = fetch_user()
    repos = fetch_repos()
    print(f"      {user.get('login', USERNAME)}: {len(repos)} repo(s) returned")

    print("[2/5] Fetching language bytes and search counts...")
    languages = fetch_language_bytes(repos)
    commits = search_commits_count()
    merged_prs = search_count(f"author:{USERNAME} type:pr is:merged")
    issues = search_count(f"author:{USERNAME} type:issue")

    print("[3/5] Parsing contribution calendar...")
    calendar = fetch_contributions_calendar()
    current_streak, longest_streak, total_contributions = streak_stats(calendar.days)
    print(f"      streak={current_streak}, longest={longest_streak}, total={total_contributions}")

    print("[4/5] Rendering SVG cards...")
    stats = ProfileStats(
        followers=int(user.get("followers", 0)),
        public_repos=int(user.get("public_repos", len(repos))),
        total_stars=sum(int(repo.get("stargazers_count", 0)) for repo in repos),
        commits=commits,
        merged_prs=merged_prs,
        issues=issues,
        current_streak=current_streak,
        longest_streak=longest_streak,
        total_contributions=total_contributions,
    )
    cards = {
        "hero.svg": generate_hero_svg(),
        "badges.svg": generate_badges_svg(stats),
        "stats.svg": generate_stats_svg(stats),
        "top-langs.svg": generate_top_langs_svg(languages),
        "streak.svg": generate_streak_svg(calendar, stats),
        "tech-stack.svg": generate_tech_stack_svg(languages),
        "footer.svg": generate_footer_svg(datetime.now(SHANGHAI_TZ).date()),
    }

    print("[5/5] Writing files...")
    output_dir.mkdir(parents=True, exist_ok=True)
    names: list[str] = []
    for name, content in cards.items():
        (output_dir / name).write_text(content, encoding="utf-8", newline="\n")
        print(f"      wrote {name}")
        names.append(name)
    print("Done.")
    return names


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate BunNiuNai profile SVG cards")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="directory for generated SVG files")
    args = parser.parse_args(argv)
    try:
        run(args.output_dir)
    except (RuntimeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
