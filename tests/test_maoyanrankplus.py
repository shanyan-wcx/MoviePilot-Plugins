"""Offline verification using real plugin methods and mocked MoviePilot chains."""
import ast
import datetime
import importlib.util
import json
import logging
import unittest
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]


class MediaType(Enum):
    TV = "电视剧"
    MOVIE = "电影"


class MetaInfo:
    def __init__(self, title):
        self.name = title
        self.begin_season = None
        self.year = None


def load_implementation(version):
    folder = ROOT / f"plugins.{version}" / "maoyanrankplus"
    spec = importlib.util.spec_from_file_location(f"genres_{version}", folder / "genres.py")
    genres = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(genres)

    # Isolate the production methods from unavailable host imports.
    tree = ast.parse((folder / "__init__.py").read_text())
    node = next(n for n in tree.body if isinstance(n, ast.ClassDef))
    method_names = {"get_form", "set_sub", "__genre_allowed", "__release_year", "__update_config",
                    "__parse_year", "__resolve_min_year", "__history_unique", "__legacy_history_key",
                    "__merge_original_history", "__import_history_once", "__apply_history_actions",
                    "__migrate_history_identity", "__air_date_year", "__tv_air_years",
                    "__has_last_air_date", "__year_allowed", "__safe_int"}
    node.body = [n for n in node.body if isinstance(n, ast.FunctionDef) and n.name in method_names]
    node.bases = []
    module = ast.Module(body=[node], type_ignores=[])
    scope = dict(vars(genres))
    scope.update(datetime=datetime, logger=logging.getLogger("test"), MediaInfo=SimpleNamespace,
                 MetaInfo=MetaInfo, MediaType=MediaType, Any=Any, Dict=Dict, List=List, Tuple=Tuple,
                 settings=SimpleNamespace(TZ="Asia/Shanghai"), pytz=SimpleNamespace(timezone=ZoneInfo))
    exec(compile(module, str(folder / "__init__.py"), "exec"), scope)
    return genres, scope["MaoyanRankPlus"]


def media(title, genres=None, **kwargs):
    values = dict(title=title, title_year=title, year="2026", type=MediaType.TV,
                  media_source=SimpleNamespace(value="tmdb"), media_id="123", tmdb_id=123,
                  genres=genres or [], genre_ids=[], overview="", tmdb_info={}, douban_info={},
                  douban_id=None, imdb_id=None, get_poster_image=lambda: "")
    values.update(kwargs)
    return SimpleNamespace(**values)


def plugin_for(cls, selected, recognized, douban=None, blacklist=None, tmdb=None):
    p = cls()
    p._genres = selected
    p._genre_blacklist = blacklist or []
    p._min_year = ""
    p._douban_genres = True
    p.chain = Mock()
    p.chain.recognize_media.side_effect = lambda meta, **_: recognized.get(meta.name)
    p.chain.douban_info.return_value = douban
    p.chain.match_doubaninfo.return_value = douban
    p.chain.tmdb_info.return_value = tmdb
    p.chain.match_tmdbinfo.return_value = tmdb
    p.downloadchain = Mock()
    p.downloadchain.get_no_exists_info.return_value = (False, {})
    p.subscribechain = Mock()
    p.subscribechain.exists.return_value = False
    p._MaoyanRankPlus__resolve_tv_subscribe_season = Mock(return_value=1)
    return p


def rank(*names):
    return [{"title": n, "releaseInfo": "开播首日"} for n in names]


class GenreTests(unittest.TestCase):
    def test_structured_fields_and_aliases(self):
        for version in ("v2", "v3"):
            with self.subTest(version=version):
                g, _ = load_implementation(version)
                actual = g.media_genres(media("A", [{"name": "Drama"}, {"name": "愛情"}],
                                              genre_ids=[10765], douban_info={"genres": ["古装"]}))
                self.assertTrue(g.matches_genres(g.selected_genres("言情"), actual))
                self.assertTrue(g.matches_genres(g.selected_genres(["科幻"]), actual))
                self.assertTrue(g.matches_genres(g.selected_genres(["古装"]), actual))
                self.assertFalse(g.matches_genres(g.selected_genres(["犯罪"]), actual))
                self.assertFalse(g.matches_genres({"爱情"}, {"剧情"}))
                self.assertFalse(g.matches_genres({"爱情"}, set()))
                self.assertTrue(g.matches_genres(set(), set()))
                self.assertEqual(g.selected_genres("爱情，古装; 喜剧"), {"爱情", "古装", "喜剧"})

    def test_only_matching_ranks_subscribe(self):
        for version in ("v2", "v3"):
            with self.subTest(version=version):
                _, cls = load_implementation(version)
                p = plugin_for(cls, ["爱情", "古装"], {
                    "romance": media("romance", [{"name": "爱情"}]),
                    "crime": media("crime", [{"name": "犯罪"}]),
                    "unknown": media("unknown"),
                    "costume": media("costume", ["古装"]),
                })
                p._douban_genres = False
                history = []
                p.set_sub(rank("romance", "crime", "unknown", "costume"), history, MediaType.TV)
                self.assertEqual([c.kwargs["title"] for c in p.subscribechain.add.call_args_list],
                                 ["romance", "costume"])
                self.assertEqual(p.downloadchain.get_no_exists_info.call_count, 2)
                self.assertEqual([h["title"] for h in history], ["romance", "costume"])
                p.set_sub(rank("romance"), history, MediaType.TV)
                self.assertEqual(p.subscribechain.add.call_count, 2)

    def test_douban_enrichment_and_failure(self):
        for version in ("v2", "v3"):
            with self.subTest(version=version):
                _, cls = load_implementation(version)
                p = plugin_for(cls, ["爱情"], {"A": media("A", ["剧情"], douban_id="456")},
                               {"genres": ["爱情", "剧情"]})
                p.set_sub(rank("A"), [], MediaType.TV)
                p.chain.douban_info.assert_called_once_with(doubanid="456", mtype=MediaType.TV)
                p.subscribechain.add.assert_called_once()
                p.subscribechain.add.reset_mock()
                p.chain.douban_info.side_effect = RuntimeError("network error")
                with self.assertLogs("test", "WARNING"):
                    p.set_sub(rank("A"), [], MediaType.TV)
                p.subscribechain.add.assert_not_called()
                p = plugin_for(cls, ["爱情"], {"A": media("A", ["Drama"])}, {"genres": ["爱情"]})
                p.set_sub(rank("A"), [], MediaType.TV)
                p.chain.match_doubaninfo.assert_called_once()
                p.subscribechain.add.assert_called_once()

    def test_blacklist_overrides_whitelist_across_sources(self):
        for version in ("v2", "v3"):
            with self.subTest(version=version):
                _, cls = load_implementation(version)
                p = plugin_for(cls, ["剧情", "爱情"], {
                    "A": media("A", ["剧情"], douban_id="456"),
                }, douban={"genres": ["犯罪"]}, blacklist=["犯罪"])
                history = []
                p.set_sub(rank("A"), history, MediaType.TV)
                p.chain.douban_info.assert_called_once_with(doubanid="456", mtype=MediaType.TV)
                p.chain.tmdb_info.assert_not_called()
                p.subscribechain.add.assert_not_called()
                p.downloadchain.get_no_exists_info.assert_not_called()
                self.assertEqual(history, [])

    def test_tmdb_enrichment_of_douban_media(self):
        for version in ("v2", "v3"):
            with self.subTest(version=version):
                _, cls = load_implementation(version)
                a = media("A", ["爱情"], media_source=SimpleNamespace(value="douban"),
                          douban_id="456", douban_info={"genres": ["爱情"]})
                p = plugin_for(cls, ["爱情"], {"A": a}, blacklist=["犯罪"],
                               tmdb={"genre_ids": [80, 18]})
                p.set_sub(rank("A"), [], MediaType.TV)
                p.chain.tmdb_info.assert_called_once_with(tmdbid=123, mtype=MediaType.TV)
                p.chain.douban_info.assert_not_called()
                p.subscribechain.add.assert_not_called()
                self.assertEqual(a.genres, ["爱情"])
                a.tmdb_id = None
                p.set_sub(rank("A"), [], MediaType.TV)
                p.chain.match_tmdbinfo.assert_called_once()
                p.subscribechain.add.assert_not_called()

    def test_blacklist_only_and_overlaps_and_composites(self):
        for version in ("v2", "v3"):
            with self.subTest(version=version):
                g, cls = load_implementation(version)
                self.assertEqual(g.blacklist_hits({"科幻"}, {"科幻奇幻"}), set())
                self.assertEqual(g.blacklist_hits({"科幻"}, {"科幻奇幻", "科幻"}), {"科幻"})
                self.assertEqual(g.blacklist_hits({"科幻", "奇幻"}, {"科幻奇幻"}), {"科幻奇幻"})
                self.assertEqual(g.blacklist_hits({"科幻奇幻"}, {"科幻奇幻"}), {"科幻奇幻"})
                p = plugin_for(cls, [], {"A": media("A", ["剧情"]),
                                         "B": media("B", ["犯罪"]),
                                         "C": media("C", [])}, blacklist=["crime"])
                p._douban_genres = False
                p.set_sub(rank("A", "B", "C"), [], MediaType.TV)
                self.assertEqual([c.kwargs["title"] for c in p.subscribechain.add.call_args_list],
                                 ["A", "C"])
                p._genres = ["剧情"]
                p._genre_blacklist = ["剧情"]
                p.subscribechain.add.reset_mock()
                p.set_sub(rank("A"), [], MediaType.TV)
                p.subscribechain.add.assert_not_called()

    def test_combines_existing_sources_without_extra_queries(self):
        for version in ("v2", "v3"):
            with self.subTest(version=version):
                _, cls = load_implementation(version)
                a = media("A", ["Drama"], tmdb_info={"genre_ids": [18]},
                          douban_info={"genres": ["古装", "爱情"]})
                p = plugin_for(cls, ["爱情"], {"A": a}, blacklist=["犯罪"])
                p.set_sub(rank("A"), [], MediaType.TV)
                p.subscribechain.add.assert_called_once()
                p.chain.douban_info.assert_not_called()
                p.chain.match_doubaninfo.assert_not_called()
                p.chain.tmdb_info.assert_not_called()
                p.chain.match_tmdbinfo.assert_not_called()

    def test_source_failure_uses_available_metadata(self):
        for version in ("v2", "v3"):
            with self.subTest(version=version):
                _, cls = load_implementation(version)
                p = plugin_for(cls, ["剧情"], {"A": media("A", ["剧情"])}, blacklist=["犯罪"])
                p.chain.match_doubaninfo.side_effect = RuntimeError("network error")
                with self.assertLogs("test", "WARNING"):
                    p.set_sub(rank("A"), [], MediaType.TV)
                p.subscribechain.add.assert_called_once()

    def test_empty_filter_preserves_behavior(self):
        for version in ("v2", "v3"):
            _, cls = load_implementation(version)
            p = plugin_for(cls, [], {"A": media("A")})
            p.set_sub(rank("A"), [], MediaType.TV)
            p.subscribechain.add.assert_called_once()
            p.chain.douban_info.assert_not_called()
            p.chain.match_doubaninfo.assert_not_called()
            p.chain.tmdb_info.assert_not_called()
            p.chain.match_tmdbinfo.assert_not_called()

    def test_fixed_year_and_genre_filters_apply_to_every_media_type(self):
        for version in ("v2", "v3"):
            for mtype in (MediaType.TV, MediaType.MOVIE):
                with self.subTest(version=version, mtype=mtype):
                    _, cls = load_implementation(version)
                    recognized = {
                        "old": media("old", ["爱情"], year="2024", type=mtype),
                        "boundary": media("boundary", ["爱情"], year=2025, type=mtype),
                        "new": media("new", ["爱情"], year="2026", type=mtype),
                        "unknown": media("unknown", ["爱情"], year=None, type=mtype),
                        "wrong_genre": media("wrong_genre", ["犯罪"], year="2026", type=mtype),
                    }
                    p = plugin_for(cls, ["爱情"], recognized)
                    p._min_year = "2025"
                    p._douban_genres = False
                    history = []
                    p.set_sub(rank(*recognized), history, mtype)
                    self.assertEqual([c.kwargs["title"] for c in p.subscribechain.add.call_args_list],
                                     ["boundary", "new"])
                    self.assertEqual([h["title"] for h in history], ["boundary", "new"])
                    self.assertEqual(p.downloadchain.get_no_exists_info.call_count, 2)

    def test_tv_year_includes_cross_year_updates_and_regular_new_seasons(self):
        for version in ("v2", "v3"):
            with self.subTest(version=version):
                _, cls = load_implementation(version)
                recognized = {
                    "cross_year": media("cross_year", ["爱情"], year="2025",
                                        tmdb_info={"last_air_date": "2026-01-02"}),
                    "new_season": media("new_season", ["爱情"], year="2020",
                                        tmdb_info={"last_air_date": "2024-11-08", "seasons": [
                                            {"season_number": 1, "air_date": "2020-01-01"},
                                            {"season_number": 2, "air_date": "2026-04-01"}]}),
                    "season_years": media("season_years", ["爱情"], year="2020",
                                          season_years={1: "2020", 2: "2026"}),
                    "next_episode": media("next_episode", ["爱情"], year="2025",
                                          next_episode_to_air={"air_date": "2026-01-01", "season_number": 1}),
                    "last_episode": media("last_episode", ["爱情"], year="2025",
                                          tmdb_info={"last_episode_to_air": {"air_date": "2026-01-02",
                                                                            "season_number": 1}}),
                    "ended": media("ended", ["爱情"], year="2025",
                                   tmdb_info={"last_air_date": "2025-12-31"}),
                    "status_only": media("status_only", ["爱情"], year="2020",
                                         tmdb_info={"status": "Returning Series", "in_production": True}),
                    "special_only": media("special_only", ["爱情"], year="2020",
                                          tmdb_info={"last_air_date": "2020-12-31", "seasons": [
                                              {"season_number": 0, "air_date": "2026-01-01"}]}),
                    "no_year": media("no_year", ["爱情"], year=None,
                                     tmdb_info={"last_air_date": "2026-02-02"}),
                    "bad_date": media("bad_date", ["爱情"], year="2020",
                                      tmdb_info={"last_air_date": "2026-02-30", "seasons": 1}),
                    "wrong_genre": media("wrong_genre", ["犯罪"], year="2020",
                                         tmdb_info={"last_air_date": "2026-01-01"}),
                }
                p = plugin_for(cls, ["爱情"], recognized)
                p._min_year = "2026"
                p._douban_genres = False
                p.set_sub(rank(*recognized), [], MediaType.TV)
                self.assertEqual([c.kwargs["title"] for c in p.subscribechain.add.call_args_list],
                                 ["cross_year", "new_season", "season_years",
                                  "next_episode", "last_episode", "no_year"])
                # Only incomplete older metadata triggers an extra TMDB request.
                self.assertEqual(p.chain.tmdb_info.call_count, 2)

    def test_tv_year_enrichment_and_movie_year_unchanged(self):
        for version in ("v2", "v3"):
            with self.subTest(version=version):
                _, cls = load_implementation(version)
                p = plugin_for(cls, [], {"A": media("A", year="2025", tmdb_id=123)},
                               tmdb={"last_air_date": "2026-01-01"})
                p._min_year = "2026"
                p.set_sub(rank("A"), [], MediaType.TV)
                p.chain.tmdb_info.assert_called_once_with(tmdbid=123, mtype=MediaType.TV)
                p.subscribechain.add.assert_called_once()
                # Movie metadata must not be rescued by television-specific dates.
                p.subscribechain.add.reset_mock()
                p.chain.tmdb_info.reset_mock()
                p.chain.recognize_media.side_effect = lambda **_: media(
                    "A", year="2025", type=MediaType.MOVIE, tmdb_info={"last_air_date": "2026-01-01"})
                p.set_sub(rank("A"), [], MediaType.MOVIE)
                p.subscribechain.add.assert_not_called()
                p.chain.tmdb_info.assert_not_called()

    def test_tv_year_match_short_metadata_then_fetch_and_failure(self):
        for version in ("v2", "v3"):
            with self.subTest(version=version):
                _, cls = load_implementation(version)
                a = media("A", year="2024", tmdb_id=None,
                          media_source=SimpleNamespace(value="douban"))
                p = plugin_for(cls, [], {"A": a})
                p._min_year = "2026"
                p.chain.match_tmdbinfo.return_value = {"id": 987, "first_air_date": "2024-01-01"}
                p.chain.tmdb_info.return_value = {"last_air_date": "2026-01-01"}
                p.set_sub(rank("A"), [], MediaType.TV)
                p.chain.match_tmdbinfo.assert_called_once()
                p.chain.tmdb_info.assert_called_once_with(tmdbid=987, mtype=MediaType.TV)
                p.subscribechain.add.assert_called_once()
                p.subscribechain.add.reset_mock()
                p.chain.tmdb_info.side_effect = RuntimeError("network error")
                with self.assertLogs("test", "WARNING"):
                    p.set_sub(rank("A"), [], MediaType.TV)
                p.subscribechain.add.assert_not_called()

    def test_current_year_rollover_uses_configured_timezone(self):
        for version in ("v2", "v3"):
            with self.subTest(version=version):
                _, cls = load_implementation(version)
                p = plugin_for(cls, [], {"A": media("A", year="2026"),
                                          "B": media("B", year="2027")})
                p._min_year = "当年"
                clock = Mock(wraps=datetime.datetime)
                dates = iter([datetime.datetime(2026, 12, 31, 15, 59, tzinfo=datetime.timezone.utc),
                              datetime.datetime(2026, 12, 31, 16, 0, tzinfo=datetime.timezone.utc)])
                clock.now.side_effect = lambda tz=None: (next(dates).astimezone(tz) if tz is not None
                                                       else datetime.datetime(2026, 12, 31))
                fake_datetime = SimpleNamespace(datetime=clock, date=datetime.date, timedelta=datetime.timedelta)
                with patch.dict(cls.set_sub.__globals__, {"datetime": fake_datetime}):
                    p.set_sub(rank("A", "B"), [], MediaType.TV)
                    self.assertEqual([c.kwargs["title"] for c in p.subscribechain.add.call_args_list],
                                     ["A", "B"])
                    p.subscribechain.add.reset_mock()
                    p.set_sub(rank("A", "B"), [], MediaType.TV)
                    self.assertEqual([c.kwargs["title"] for c in p.subscribechain.add.call_args_list], ["B"])
                self.assertEqual(p._min_year, "当年")

    def test_year_input_validation_and_unrestricted_mode(self):
        for version in ("v2", "v3"):
            with self.subTest(version=version):
                _, cls = load_implementation(version)
                resolver = cls._MaoyanRankPlus__resolve_min_year
                for blank in ("", "  ", None):
                    self.assertIsNone(resolver(blank, 2026))
                self.assertEqual(resolver(" current ", 2027), 2027)
                self.assertEqual(resolver(2025, 2026), 2025)
                for invalid in (0, False, 2025.0, "20", "2025年", "2025-2026", "abc"):
                    with self.assertRaises(ValueError):
                        resolver(invalid, 2026)
                p = plugin_for(cls, [], {"A": media("A", year=None)})
                p._min_year = "invalid"
                with self.assertLogs("test", "ERROR"):
                    p.set_sub(rank("A"), [], MediaType.TV)
                p.chain.recognize_media.assert_not_called()
                p.subscribechain.add.assert_not_called()
                p._min_year = ""
                p.set_sub(rank("A"), [], MediaType.TV)
                p.subscribechain.add.assert_called_once()

    def test_original_history_import_preserves_both_and_deduplicates(self):
        for version in ("v2", "v3"):
            with self.subTest(version=version):
                _, cls = load_implementation(version)
                plus = [{"title": "A", "unique": "maoyanrankplus: MediaType.TV_A_2026", "time": "plus"},
                        {"title": "B", "unique": "maoyanrankplus: MediaType.TV_B_2026"}]
                original = [{"title": "A", "unique": "maoyanrank: MediaType.TV_A_2026", "time": "original"},
                            {"title": "C", "unique": "maoyanrank: MediaType.TV_C_2026", "tmdbid": 42},
                            {"title": "C", "unique": "maoyanrank: MediaType.TV_C_2026", "tmdbid": 42},
                            {"title": "C", "unique": "maoyanrank: MediaType.TV_C_2025", "tmdbid": 42},
                            None, {"title": ""}]
                snapshot = json.dumps(original)
                p = plugin_for(cls, [], {"C": media("C", year="2026")})
                db = {"MaoyanRank": original, "MaoyanRankPlus": plus}
                p.get_data = Mock(side_effect=lambda key, plugin_id="MaoyanRankPlus": db.get(plugin_id))
                p.save_data = Mock(side_effect=lambda key, value: db.update({"MaoyanRankPlus": value}))
                p.del_data = Mock()
                p._MaoyanRankPlus__update_config = Mock()
                p._import_original_history = True
                p._clear = True
                with self.assertLogs("test", "INFO") as logs:
                    p._MaoyanRankPlus__apply_history_actions()
                self.assertIn("新增 2 条，重复 2 条，无效 2 条", " ".join(logs.output))
                p.get_data.assert_any_call("history", plugin_id="MaoyanRank")
                p.save_data.assert_called_once()
                p.del_data.assert_not_called()
                p.subscribechain.add.assert_not_called()
                self.assertFalse(p._import_original_history)
                self.assertFalse(p._clear)
                p._MaoyanRankPlus__update_config.assert_called_once()
                self.assertEqual(json.dumps(original), snapshot)
                merged = db["MaoyanRankPlus"]
                self.assertEqual(merged[:2], plus)
                self.assertEqual(merged[2]["unique"], "maoyanrankplus: MediaType.TV_C_2026")
                self.assertEqual(merged[3]["unique"], "maoyanrankplus: MediaType.TV_C_2025")
                self.assertEqual(len(merged), 4)
                p._import_original_history = True
                p._MaoyanRankPlus__apply_history_actions()
                p.save_data.assert_called_once()  # repeated import is idempotent
                # Imported history must suppress the same rank entry before recognition.
                clock = Mock(wraps=datetime.datetime)
                clock.now.return_value = datetime.datetime(2026, 12, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
                with patch.dict(cls.set_sub.__globals__, {"datetime": SimpleNamespace(datetime=clock)}):
                    p.set_sub(rank("C"), merged, MediaType.TV)
                p.chain.recognize_media.assert_not_called()
                p.subscribechain.add.assert_not_called()

    def test_import_absent_or_invalid_history_does_not_overwrite(self):
        for version in ("v2", "v3"):
            for source in (None, [], {"bad": "format"}):
                with self.subTest(version=version, source=source):
                    _, cls = load_implementation(version)
                    p = cls()
                    p._import_original_history = True
                    p._clear = False
                    p.get_data = Mock(side_effect=lambda key, plugin_id=None: source if plugin_id else [])
                    p.save_data = Mock()
                    p.del_data = Mock()
                    p._MaoyanRankPlus__update_config = Mock()
                    p._MaoyanRankPlus__apply_history_actions()
                    p.save_data.assert_not_called()
                    p.del_data.assert_not_called()
                    self.assertFalse(p._import_original_history)
                    p._MaoyanRankPlus__update_config.assert_called_once()

    def test_v3_migrates_imported_legacy_tmdb_record_without_touching_original(self):
        _, cls = load_implementation("v3")
        original = [{"title": "A", "unique": "maoyanrank: MediaType.TV_A_2020", "tmdbid": 123}]
        db = {"MaoyanRank": original, "MaoyanRankPlus": []}
        p = cls()
        p.get_data = Mock(side_effect=lambda key, plugin_id="MaoyanRankPlus": db.get(plugin_id))
        p.save_data = Mock(side_effect=lambda key, value: db.update({"MaoyanRankPlus": value}))
        source_tmdb = SimpleNamespace(value="tmdb")

        def resolve(media_source, media_id):
            return (source_tmdb, str(media_id)) if media_id and media_source else (None, None)

        p._MaoyanRankPlus__import_history_once()
        with patch.dict(cls._MaoyanRankPlus__migrate_history_identity.__globals__,
                        {"MediaSource": SimpleNamespace(TMDB=source_tmdb),
                         "resolve_media_identity": resolve}):
            p._MaoyanRankPlus__migrate_history_identity()
        self.assertEqual(db["MaoyanRankPlus"], [{"title": "A",
                         "unique": "maoyanrankplus: MediaType.TV_A_2020",
                         "media_source": "tmdb", "media_id": "123"}])
        self.assertEqual(original, [{"title": "A",
                         "unique": "maoyanrank: MediaType.TV_A_2020", "tmdbid": 123}])
        p._MaoyanRankPlus__import_history_once()
        self.assertEqual(len(db["MaoyanRankPlus"]), 1)

    def test_legacy_history_without_unique_dedupes_across_identity_formats(self):
        for version in ("v2", "v3"):
            _, cls = load_implementation(version)
            existing = [{"title": "A", "type": "电视剧", "year": 2020, "time": "2020-01-01",
                         "media_source": "tmdb", "media_id": "123"}]
            original = [{"title": "A", "type": "电视剧", "year": "2020", "time": "2020-01-01",
                         "tmdbid": 123}]
            merged, added, skipped, invalid = cls._MaoyanRankPlus__merge_original_history(existing, original)
            self.assertEqual((added, skipped, invalid), (0, 1, 0))
            self.assertEqual(merged, existing)

    def test_year_dropdown_is_single_select_and_dynamic(self):
        def find_year_field(node):
            if isinstance(node, list):
                for child in node:
                    result = find_year_field(child)
                    if result is not None:
                        return result
            elif isinstance(node, dict):
                if node.get("props", {}).get("model") == "min_year":
                    return node
                return find_year_field(node.get("content", []))
            return None

        for version in ("v2", "v3"):
            with self.subTest(version=version):
                _, cls = load_implementation(version)
                p = cls()
                clock = Mock(wraps=datetime.datetime)
                dates = iter([datetime.datetime(2026, 12, 31, 15, 59, tzinfo=datetime.timezone.utc),
                              datetime.datetime(2026, 12, 31, 16, 0, tzinfo=datetime.timezone.utc)])
                clock.now.side_effect = lambda tz: next(dates).astimezone(tz)
                with patch.dict(cls.get_form.__globals__, {"datetime": SimpleNamespace(datetime=clock)}):
                    for current_year in (2026, 2027):
                        form, defaults = p.get_form()
                        field = find_year_field(form)
                        self.assertEqual(field["component"], "VSelect")
                        self.assertFalse(field["props"]["multiple"])
                        expected = [{"title": "不限制", "value": ""},
                                    {"title": "当年", "value": "当年"}]
                        expected += [{"title": str(y), "value": str(y)}
                                     for y in range(current_year, 1969, -1)]
                        self.assertEqual(field["props"]["items"], expected)
                        self.assertEqual(defaults["min_year"], "")

    def test_config_and_market_contract(self):
        for version in ("v2", "v3"):
            _, cls = load_implementation(version)
            form, defaults = cls().get_form()
            self.assertEqual(defaults["genres"], [])
            self.assertEqual(defaults["genre_blacklist"], [])
            self.assertEqual(defaults["min_year"], "")
            self.assertFalse(defaults["import_original_history"])
            self.assertTrue(defaults["douban_genres"])
            self.assertIn('"model": "genres"', json.dumps(form, ensure_ascii=False))
            self.assertIn('"model": "genre_blacklist"', json.dumps(form, ensure_ascii=False))
            self.assertIn('"model": "min_year"', json.dumps(form, ensure_ascii=False))
            self.assertIn('"model": "import_original_history"', json.dumps(form, ensure_ascii=False))
            self.assertIn('"model": "douban_genres"', json.dumps(form, ensure_ascii=False))
            index = json.loads((ROOT / f"package.{version}.json").read_text())["MaoyanRankPlus"]
            tree = ast.parse((ROOT / f"plugins.{version}/maoyanrankplus/__init__.py").read_text())
            main_cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
            attrs = {n.targets[0].id: ast.literal_eval(n.value) for n in main_cls.body
                     if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
                     and n.targets[0].id in ("plugin_version", "plugin_name", "plugin_config_prefix")}
            self.assertEqual(main_cls.name, "MaoyanRankPlus")
            self.assertEqual(attrs["plugin_version"], index["version"])
            self.assertEqual(attrs["plugin_name"], index["name"])
            self.assertEqual(attrs["plugin_config_prefix"], "maoyanrankplus_")
            self.assertFalse(index["release"])


if __name__ == "__main__":
    unittest.main()
