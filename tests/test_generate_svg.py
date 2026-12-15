"""Offline unit tests for the profile SVG generator."""

from __future__ import annotations

import sys
import unittest
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.generate_svg import (  # noqa: E402
    ContributionCalendar,
    ProfileStats,
    generate_badges_svg,
    generate_footer_svg,
    generate_hero_svg,
    generate_stats_svg,
    generate_streak_svg,
    generate_tech_stack_svg,
    generate_top_langs_svg,
    parse_contributions,
    streak_stats,
)


class ContributionParsingTests(unittest.TestCase):
    def test_current_tooltip_markup(self) -> None:
        html = """
        <table>
          <tr>
            <td data-date="2026-12-13" data-level="0" id="cell-1"></td>
            <td data-date="2026-12-14" data-level="1" id="cell-2"></td>
            <td data-date="2026-12-15" data-level="4" id="cell-3"></td>
          </tr>
        </table>
        <tool-tip for="cell-1">No contributions on December 13th.</tool-tip>
        <tool-tip for="cell-2">1 contribution on December 14th.</tool-tip>
        <tool-tip for="cell-3">12 contributions on December 15th.</tool-tip>
        """

        calendar = parse_contributions(html)

        self.assertEqual(
            calendar.days,
            {
                date(2026, 12, 13): 0,
                date(2026, 12, 14): 1,
                date(2026, 12, 15): 12,
            },
        )
        self.assertEqual(calendar.levels, {date(2026, 12, 13): 0, date(2026, 12, 14): 1, date(2026, 12, 15): 4})

    def test_legacy_data_count_markup(self) -> None:
        html = """
        <td data-date="2026-01-01" data-level="2" data-count="5"></td>
        <td data-date="2026-01-02" data-level="0" data-count="0"></td>
        """

        calendar = parse_contributions(html)

        self.assertEqual(calendar.days, {date(2026, 1, 1): 5, date(2026, 1, 2): 0})
        self.assertEqual(calendar.levels, {date(2026, 1, 1): 2, date(2026, 1, 2): 0})

    def test_unknown_or_incomplete_markup_fails_loudly(self) -> None:
        with self.assertRaisesRegex(ValueError, "No contribution cells"):
            parse_contributions("<p>GitHub changed its page</p>")

        with self.assertRaisesRegex(ValueError, "Could not read contribution count"):
            parse_contributions('<td data-date="2026-01-01" data-level="2"></td>')

    def test_tooltip_entities_and_whitespace(self) -> None:
        html = """
        <td data-date="2026-02-01" data-level="0" id="cell-1"></td>
        <tool-tip for="cell-1">
          No contributions on February&nbsp;1st.
        </tool-tip>
        """

        calendar = parse_contributions(html)

        self.assertEqual(calendar.days, {date(2026, 2, 1): 0})
        self.assertEqual(calendar.levels, {date(2026, 2, 1): 0})


class StreakTests(unittest.TestCase):
    def test_streaks_and_total(self) -> None:
        days = {
            date(2026, 1, 1): 2,
            date(2026, 1, 2): 1,
            date(2026, 1, 3): 0,
            date(2026, 1, 4): 1,
            date(2026, 1, 5): 1,
            date(2026, 1, 6): 1,
            date(2026, 1, 7): 0,
            date(2026, 1, 8): 1,
        }

        self.assertEqual(streak_stats(days), (1, 3, 7))

    def test_streak_stays_alive_until_yesterday(self) -> None:
        days = {date(2026, 1, 1): 1, date(2026, 1, 2): 1, date(2026, 1, 3): 1, date(2026, 1, 4): 0}

        self.assertEqual(streak_stats(days), (3, 3, 3))

    def test_streak_expires_after_a_full_missed_day(self) -> None:
        days = {
            date(2026, 1, 1): 1,
            date(2026, 1, 2): 1,
            date(2026, 1, 3): 1,
            date(2026, 1, 4): 0,
            date(2026, 1, 5): 0,
        }

        self.assertEqual(streak_stats(days), (0, 3, 3))

    def test_empty_calendar(self) -> None:
        self.assertEqual(streak_stats({}), (0, 0, 0))


class RenderTests(unittest.TestCase):
    def setUp(self) -> None:
        start = date(2026, 1, 1)
        days = {}
        levels = {}
        for offset in range(14):
            day = start + timedelta(days=offset)
            count = 0 if offset % 5 == 0 else offset
            days[day] = count
            levels[day] = 0 if count == 0 else min(4, offset % 5)
        self.calendar = ContributionCalendar(days=days, levels=levels)
        self.stats = ProfileStats(
            followers=12,
            public_repos=6,
            total_stars=1234,
            commits=170,
            merged_prs=5,
            issues=3,
            current_streak=7,
            longest_streak=21,
            total_contributions=183,
        )
        self.languages = {"Go": 574749, "Python": 538749, "C++": 342087, "Vue": 133164, "PowerShell": 84841}

    def assertValidSvg(self, content: str) -> ET.Element:
        root = ET.fromstring(content)
        self.assertEqual(root.tag, "{http://www.w3.org/2000/svg}svg")
        self.assertNotIn("href=", content)
        return root

    def test_all_cards_render_valid_svg(self) -> None:
        cards = {
            "hero": generate_hero_svg(),
            "badges": generate_badges_svg(self.stats),
            "stats": generate_stats_svg(self.stats),
            "top-langs": generate_top_langs_svg(self.languages),
            "streak": generate_streak_svg(self.calendar, self.stats),
            "tech-stack": generate_tech_stack_svg(self.languages),
            "footer": generate_footer_svg(date(2026, 12, 15)),
        }

        for name, content in cards.items():
            with self.subTest(card=name):
                self.assertValidSvg(content)

        self.assertIn("1,234", cards["stats"])
        self.assertIn("BunNiuNai", cards["hero"])
        self.assertIn("2026-12-15", cards["footer"])

    def test_language_percentages_use_byte_totals(self) -> None:
        content = generate_top_langs_svg(self.languages)
        total = sum(self.languages.values())

        self.assertIn(f"{self.languages['Go'] / total * 100:.1f}%", content)
        self.assertIn(f"{self.languages['Python'] / total * 100:.1f}%", content)
        self.assertIn("Go", content)

    def test_empty_languages_and_missing_counts_do_not_crash(self) -> None:
        empty_stats = ProfileStats(0, 0, 0, 0, 0, 0, 0, 0, 0)

        self.assertValidSvg(generate_top_langs_svg({}))
        self.assertValidSvg(generate_tech_stack_svg({}))
        self.assertValidSvg(generate_badges_svg(empty_stats))
        self.assertValidSvg(generate_stats_svg(empty_stats))
        self.assertValidSvg(generate_streak_svg(ContributionCalendar({}, {}), empty_stats))


if __name__ == "__main__":
    unittest.main()
