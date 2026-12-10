# SPDX-License-Identifier: GPL-3.0-only
# Based on MoviePilot-Plugins MaoyanRank by 逗猫; modified 2026-12-10.
import datetime
import json
import random
import re
from threading import Event
from typing import Tuple, List, Dict, Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import pytz
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.chain.download import DownloadChain
from app.chain.subscribe import SubscribeChain
from app.chain.tmdb import TmdbChain
from app.sdk.config import settings
from app.sdk.media import MediaInfo
from app.sdk.browser import launch_browser_context
from app.sdk.media import MetaInfo
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase
from app.schemas import MediaSource, MediaType
from app.sdk.network import RequestUtils
from app.sdk.media import normalize_media_source, resolve_media_identity


from .genres import GENRE_OPTIONS, selected_genres, media_genres, raw_genres, matches_genres, blacklist_hits, source_genres


class MaoyanRankPlus(_PluginBase):
    """
    获取猫眼的排行榜进行订阅,建议每天一次
    电影获取的url: https://piaofang.maoyan.com/dashboard-ajax/movie
    电视剧获取的url: {tv_url}?showDate=20240223&seriesType=0&platformType=0
        参数 showDate: 时间具体到天
        参数 seriesType: 代表类型 0: 电视剧 1: 网络剧 2: 综艺 不传递-1代表电视剧+网络剧
        参数 platformType: 代表平台 0 全网 3 腾讯视频 2 爱奇艺 1 优酷 7 芒果 5 搜狐 4 乐视 6 PPTV 20 网络电影networkHot=3

    详情链接:
    https://piaofang.maoyan.com/dashboard/movie?movieId=1489349
    https://piaofang.maoyan.com/dashboard/web-heat?movieId=1484643

    """
    # 插件名称
    plugin_name = "猫眼榜单订阅 Plus"
    # 插件描述
    plugin_desc = "监控猫眼榜单，支持年份、题材白名单/黑名单及 TMDB、豆瓣联合筛选。"
    # 插件图标
    plugin_icon = "https://raw.githubusercontent.com/baozaodetudou/MoviePilot-Plugins/main/icons/maoyan.jpg"
    # 插件版本
    plugin_version = "4.6.0"
    # 插件作者
    plugin_author = "shanyan-wcx（基于逗猫原版）"
    # 作者主页
    author_url = "https://github.com/shanyan-wcx"
    # 插件配置项ID前缀
    plugin_config_prefix = "maoyanrankplus_"
    # 加载顺序
    plugin_order = 6
    # 可使用的用户级别
    auth_level = 1

    # 退出事件
    _event = Event()
    # 私有属性
    downloadchain: DownloadChain = None
    subscribechain: SubscribeChain = None
    _scheduler = None
    _enabled = False
    _onlyonce = False
    _cron = ""
    _clear = False
    _import_original_history = False
    # type细分 movie: 电影 web-heat 电视榜单 web-tv 网剧 zongyi 综艺  web-movie 网络电影
    _type = ['movie', 'web-heat', 'web-tv', 'zongyi', 'web-movie']

    _num = 10
    _genres = None
    _genre_blacklist = None
    _min_year = ""
    _douban_genres = True
    _all_enabled: bool = False
    _all_num = 10
    _tx_enabled: bool = False
    _tx_num = 10
    _iqy_enabled: bool = False
    _iqy_num = 10
    _mg_enabled: bool = False
    _mg_num = 10
    _yk_enabled: bool = False
    _yk_num = 10

    def init_plugin(self, config: dict = None):
        """加载榜单配置并按周期或一次性开关注册刷新任务。"""
        self.downloadchain = DownloadChain()
        self.subscribechain = SubscribeChain()

        # 独立的筛选配置，旧配置未包含该字段时维持原行为。
        config = config or {}
        self._genres = config.get("genres") or []
        self._genre_blacklist = config.get("genre_blacklist") or []
        self._min_year = config.get("min_year", "")
        self._import_original_history = bool(config.get("import_original_history", False))
        self._douban_genres = config.get("douban_genres", True)
        if config:
            self._enabled = config.get("enabled")
            self._cron = config.get("cron")
            self._clear = config.get("clear")
            self._onlyonce = config.get("onlyonce")

            self._type = config.get("type")
            self._num = config.get("num", 10)

            self._all_enabled = config.get("all_enabled", False)
            self._tx_enabled = config.get("tx_enabled", False)
            self._iqy_enabled = config.get("iqy_enabled", False)
            self._mg_enabled = config.get("mg_enabled", False)
            self._yk_enabled = config.get("yk_enabled", False)
            self._all_num = config.get("all_num", 10)
            self._tx_num = config.get("tx_num", 10)
            self._iqy_num = config.get("iqy_num", 10)
            self._mg_num = config.get("mg_num", 10)
            self._yk_num = config.get("yk_num", 10)

        # 停止现有任务
        self.stop_service()

        # 历史操作在停止旧任务后进行，且无需启用周期订阅。
        self.__apply_history_actions()
        self.__migrate_history_identity()

        if self._enabled or self._onlyonce:
            self._scheduler = BackgroundScheduler(timezone=settings.TZ)
            # 周期执行
            if self._cron:
                logger.info(f"猫眼榜单订阅服务启动，周期：{self._cron}")
                try:
                    self._scheduler.add_job(func=self.__refresh_maoyan,
                                            trigger=CronTrigger.from_crontab(self._cron),
                                            name="猫眼榜单订阅")
                except Exception as e:
                    logger.error(f"猫眼榜单订阅服务启动失败，错误信息：{str(e)}")
                    self.systemmessage.put(f"猫眼榜单订阅服务启动失败，错误信息：{str(e)}")
            else:
                self._scheduler.add_job(func=self.__refresh_maoyan, trigger=CronTrigger.from_crontab("0 9 * * *"),
                                        name="猫眼榜单订阅")
                logger.info("猫眼榜单订阅服务启动，周期：每天 09:00")

            # 一次性执行
            if self._onlyonce:
                logger.info("猫眼榜单订阅服务启动，立即运行一次")
                self._scheduler.add_job(func=self.__refresh_maoyan, trigger='date',
                                        run_date=datetime.datetime.now(
                                            tz=pytz.timezone(settings.TZ)) + datetime.timedelta(seconds=3)
                                        )
                # 关闭一次性开关
                self._onlyonce = False
                # 保存配置
                self.__update_config()

            if self._scheduler.get_jobs():
                # 启动服务
                self._scheduler.print_jobs()
                self._scheduler.start()

    @staticmethod
    def __history_unique(value) -> str | None:
        """原版和 Plus 的榜单去重标识使用相同内容，仅前缀不同。"""
        if not isinstance(value, str) or not value.strip():
            return None
        if value.startswith("maoyanrank: "):
            return "maoyanrankplus: " + value[len("maoyanrank: "):]
        return value

    @staticmethod
    def __legacy_history_key(item) -> tuple:
        """兼容无 unique 的极旧记录及 V2/V3 媒体身份格式。"""
        source = item.get("media_source")
        media_id = item.get("media_id")
        if source in ("tmdb", "themoviedb"):
            source = "tmdb"
        elif not source and item.get("tmdbid"):
            source, media_id = "tmdb", item.get("tmdbid")
        # 保留类型、名称、年份和历史时间，避免仅凭媒体 ID 合并不同季。
        return tuple(str(value or "") for value in (
            item.get("type"), item.get("title"), item.get("year"), item.get("time"), source, media_id
        ))

    @classmethod
    def __merge_original_history(cls, existing, original):
        """保留 Plus 现有记录，复制原版有效记录并按榜单唯一标识去重。"""
        if not isinstance(existing, list) or not isinstance(original, list):
            raise ValueError("历史记录格式不是列表")
        merged = list(existing)
        seen = {cls.__history_unique(item.get("unique"))
                for item in existing if isinstance(item, dict)}
        seen.discard(None)
        legacy_seen = {cls.__legacy_history_key(item) for item in existing if isinstance(item, dict)}
        added = skipped = invalid = 0
        for item in original:
            if not isinstance(item, dict) or not isinstance(item.get("title"), str) or not item["title"].strip():
                invalid += 1
                continue
            record = dict(item)
            unique = cls.__history_unique(record.get("unique"))
            if unique:
                record["unique"] = unique
                if unique in seen:
                    skipped += 1
                    continue
            elif cls.__legacy_history_key(record) in legacy_seen:
                # 只对缺少 unique 的极旧记录使用完整历史身份兜底。
                skipped += 1
                continue
            merged.append(record)
            legacy_seen.add(cls.__legacy_history_key(record))
            if unique:
                seen.add(unique)
            added += 1
        return merged, added, skipped, invalid

    def __import_history_once(self):
        """通过宿主插件数据接口读取原版；只写入 Plus 自己的历史。"""
        original = self.get_data("history", plugin_id="MaoyanRank")
        if original is None or original == []:
            logger.info("猫眼历史导入：原版暂无历史记录")
            return
        existing = self.get_data("history")
        if existing is None:
            existing = []
        merged, added, skipped, invalid = self.__merge_original_history(existing, original)
        if added:
            self.save_data("history", merged)
        logger.info(f"猫眼历史导入：新增 {added} 条，重复 {skipped} 条，无效 {invalid} 条")

    def __apply_history_actions(self):
        """一次性导入与清理互斥；同时选择时保留记录并执行导入。"""
        if self._import_original_history:
            try:
                if self._clear:
                    self._clear = False
                    logger.warning("猫眼历史导入：同时选择了清理历史，已取消清理以保留现有记录")
                self.__import_history_once()
            except Exception as err:
                logger.error(f"猫眼历史导入失败：{err}")
            finally:
                self._import_original_history = False
                self.__update_config()
        elif self._clear:
            self.del_data(key="history")
            self._clear = False
            self.__update_config()
            logger.info("历史清理完成")

    def get_state(self) -> bool:
        """返回插件启用状态。"""
        return self._enabled

    def __migrate_history_identity(self) -> None:
        """将旧猫眼榜单历史的 TMDB ID 原地迁移为统一媒体身份。"""
        history = self.get_data("history")
        if not isinstance(history, list):
            return
        changed = False
        for item in history:
            if not isinstance(item, dict):
                continue
            media_source, media_id = resolve_media_identity(
                media_source=item.get("media_source"),
                media_id=item.get("media_id"),
            )
            if not media_source:
                media_source, media_id = resolve_media_identity(
                    media_source=MediaSource.TMDB,
                    media_id=item.get("tmdbid"),
                )
            if not media_source:
                continue
            migrated = {key: value for key, value in item.items() if key != "tmdbid"}
            migrated["media_source"] = media_source.value
            migrated["media_id"] = media_id
            if migrated != item:
                item.clear()
                item.update(migrated)
                changed = True
        if changed:
            self.save_data("history", history)

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        """本插件不注册聊天命令。"""
        pass

    def get_api(self) -> List[Dict[str, Any]]:
        """本插件不注册额外 API。"""
        pass

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        """提供榜单类型、平台、数量和执行周期配置。"""
        current_year = datetime.datetime.now(pytz.timezone(settings.TZ)).year
        return [
            {
                'component': 'VForm',
                'content': [
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSwitch',
                                        'props': {
                                            'model': 'enabled',
                                            'label': '启用插件',
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSwitch',
                                        'props': {
                                            'model': 'onlyonce',
                                            'label': '立即运行一次',
                                        }
                                    }
                                ]
                            }
                        ]
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VCronField',
                                        'props': {
                                            'model': 'cron',
                                            'label': '执行周期',
                                            'placeholder': '5位cron表达式，留空自动'
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSwitch',
                                        'props': {
                                            'model': 'clear',
                                            'label': '清理历史记录',
                                        }
                                    }
                                ]
                            }
                        ]
                    },
                    {
                        'component': 'VRow',
                        'content': [{
                            'component': 'VCol',
                            'props': {'cols': 12},
                            'content': [{
                                'component': 'VSwitch',
                                'props': {
                                    'model': 'import_original_history',
                                    'label': '导入原版猫眼榜单订阅历史',
                                    'hint': '保存后一次性合并、去重；保留原版和 Plus 历史，不新增实际订阅。请勿同时清理历史。',
                                    'persistent-hint': True,
                                }
                            }]
                        }]
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 22,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSelect',
                                        'props': {
                                            'chips': True,
                                            'multiple': True,
                                            'model': 'type',
                                            'label': '订阅类型',
                                            'items': [
                                                {'title': '电影票房榜单', 'value': 'movie'},
                                                {'title': '电视剧热度榜单', 'value': 'web-heat'},
                                                {'title': '网剧热度榜单', 'value': 'web-tv'},
                                                {'title': '综艺热度榜单', 'value': 'zongyi'},
                                                {'title': '网络电影榜单', 'value': 'web-movie'},
                                            ]
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 22,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSelect',
                                        'props': {
                                            'multiple': False,
                                            'chips': True,
                                            'model': 'num',
                                            'label': '电影榜单条数',
                                            'items': [
                                                {'title': '1', 'value': 1},
                                                {'title': '2', 'value': 2},
                                                {'title': '3', 'value': 3},
                                                {'title': '5', 'value': 5},
                                                {'title': '7', 'value': 7},
                                                {'title': '10', 'value': 10}
                                            ]
                                        }
                                    }
                                ]
                            }
                        ]
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {'cols': 12, 'md': 8},
                                'content': [{
                                    'component': 'VCombobox',
                                    'props': {
                                        'model': 'genres',
                                        'label': '题材白名单（任一匹配）',
                                        'items': GENRE_OPTIONS,
                                        'multiple': True,
                                        'chips': True,
                                        'closable-chips': True,
                                        'clearable': True,
                                        'hint': '留空不限；命中任一题材即可入选，但黑名单优先。可自定义题材。',
                                        'persistent-hint': True,
                                    }
                                }]
                            },
                            {
                                'component': 'VCol',
                                'props': {'cols': 12, 'md': 4},
                                'content': [{
                                    'component': 'VSwitch',
                                    'props': {
                                        'model': 'douban_genres',
                                        'label': 'TMDB + 豆瓣联合题材',
                                        'hint': '开启时补查缺失来源，即使已命中白名单。',
                                        'persistent-hint': True,
                                    }
                                }]
                            }
                        ]
                    },
                    {
                        'component': 'VRow',
                        'content': [{
                            'component': 'VCol',
                            'props': {'cols': 12},
                            'content': [{
                                'component': 'VCombobox',
                                'props': {
                                    'model': 'genre_blacklist',
                                    'label': '题材黑名单（任一排除）',
                                    'items': GENRE_OPTIONS,
                                    'multiple': True,
                                    'chips': True,
                                    'closable-chips': True,
                                    'clearable': True,
                                    'hint': '命中任一明确黑名单题材即跳过；留空不排除。可自定义题材。',
                                    'persistent-hint': True,
                                }
                            }]
                        }]
                    },
                    {
                        'component': 'VRow',
                        'content': [{
                            'component': 'VCol',
                            'props': {'cols': 12},
                            'content': [{
                                'component': 'VSelect',
                                'props': {
                                    'model': 'min_year',
                                    'label': '年份下限（含）',
                                    'multiple': False,
                                    'items': [
                                        {'title': '不限制', 'value': ''},
                                        {'title': '当年', 'value': '当年'},
                                    ] + [
                                        {'title': str(year), 'value': str(year)}
                                        for year in range(current_year, 1969, -1)
                                    ],
                                    'hint': '电影按上映年份；剧集按首播、最近播出或新季年份，当年自动更新。无法确认则跳过。',
                                    'persistent-hint': True,
                                }
                            }]
                        }]
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                },
                                'content': [
                                    {
                                        'component': 'VAlert',
                                        'props': {
                                            'type': 'info',
                                            'variant': 'tonal',
                                            'text': '下边针对电视剧，网剧，综艺的细分类进行设置不开启则不订阅电视剧；'
                                                    '控制是并行的都打开会都进行订阅当然重复会进行过滤。'
                                        }
                                    }
                                ]
                            }
                        ]
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSwitch',
                                        'props': {
                                            'model': 'all_enabled',
                                            'label': '全网热门订阅',
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSelect',
                                        'props': {
                                            'multiple': False,
                                            'chips': True,
                                            'model': 'all_num',
                                            'label': '榜单条数',
                                            'items': [
                                                {'title': '1', 'value': 1},
                                                {'title': '2', 'value': 2},
                                                {'title': '3', 'value': 3},
                                                {'title': '5', 'value': 5},
                                                {'title': '7', 'value': 7},
                                                {'title': '10', 'value': 10}
                                            ]
                                        }
                                    }
                                ]
                            }

                        ]
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSwitch',
                                        'props': {
                                            'model': 'tx_enabled',
                                            'label': '腾讯热门订阅',
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSelect',
                                        'props': {
                                            'multiple': False,
                                            'chips': True,
                                            'model': 'tx_num',
                                            'label': '腾讯榜单条数',
                                            'items': [
                                                {'title': '1', 'value': 1},
                                                {'title': '2', 'value': 2},
                                                {'title': '3', 'value': 3},
                                                {'title': '5', 'value': 5},
                                                {'title': '7', 'value': 7},
                                                {'title': '10', 'value': 10}
                                            ]
                                        }
                                    }
                                ]
                            }

                        ]
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSwitch',
                                        'props': {
                                            'model': 'iqy_enabled',
                                            'label': '爱奇艺热门订阅',
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSelect',
                                        'props': {
                                            'multiple': False,
                                            'chips': True,
                                            'model': 'iqy_num',
                                            'label': '爱奇艺榜单条数',
                                            'items': [
                                                {'title': '1', 'value': 1},
                                                {'title': '2', 'value': 2},
                                                {'title': '3', 'value': 3},
                                                {'title': '5', 'value': 5},
                                                {'title': '7', 'value': 7},
                                                {'title': '10', 'value': 10}
                                            ]
                                        }
                                    }
                                ]
                            }

                        ]
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSwitch',
                                        'props': {
                                            'model': 'mg_enabled',
                                            'label': '芒果热门订阅',
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSelect',
                                        'props': {
                                            'multiple': False,
                                            'chips': True,
                                            'model': 'mg_num',
                                            'label': '芒果榜单条数',
                                            'items': [
                                                {'title': '1', 'value': 1},
                                                {'title': '2', 'value': 2},
                                                {'title': '3', 'value': 3},
                                                {'title': '5', 'value': 5},
                                                {'title': '7', 'value': 7},
                                                {'title': '10', 'value': 10}
                                            ]
                                        }
                                    }
                                ]
                            }

                        ]
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSwitch',
                                        'props': {
                                            'model': 'yk_enabled',
                                            'label': '优酷热门订阅',
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSelect',
                                        'props': {
                                            'multiple': False,
                                            'chips': True,
                                            'model': 'yk_num',
                                            'label': '优酷榜单条数',
                                            'items': [
                                                {'title': '1', 'value': 1},
                                                {'title': '2', 'value': 2},
                                                {'title': '3', 'value': 3},
                                                {'title': '5', 'value': 5},
                                                {'title': '7', 'value': 7},
                                                {'title': '10', 'value': 10}
                                            ]
                                        }
                                    }
                                ]
                            }

                        ]
                    },
                ]
            }
        ], {
            "enabled": False,
            "onlyonce": False,
            "cron": "",
            "clear": False,
            "import_original_history": False,
            "type": ['movie', 'web-heat', 'web-tv', 'zongyi', 'web-movie'],
            "num": 10,
            "genres": [],
            "genre_blacklist": [],
            "min_year": "",
            "douban_genres": True,
            "all_enabled": False,
            "tx_enabled": False,
            "iqy_enabled": False,
            "mg_enabled": False,
            "yk_enabled": False,
            "all_num": 10,
            "tx_num": 10,
            "iqy_num": 10,
            "mg_num": 10,
            "yk_num": 10,
        }

    def get_page(self) -> List[dict]:
        """
        拼装插件详情页面，需要返回页面配置，同时附带数据
        """
        # 查询历史记录
        historys = self.get_data('history') or []
        if not historys:
            return [
                {
                    'component': 'div',
                    'text': '暂无订阅历史',
                    'props': {
                        'class': 'text-center pa-6 text-medium-emphasis',
                    }
                }
            ]
        if not isinstance(historys, list):
            historys = [historys]

        def safe_text(value, default: str = "—") -> str:
            """
            统一处理历史记录里的空值，避免详情页直接显示 None。
            """
            if value is None:
                return default
            text = str(value).strip()
            if not text or text.lower() == "none":
                return default
            return text

        def tmdb_href(media_type: str, tmdb_id) -> str:
            """
            根据媒体类型生成 TMDB 链接，缺少 ID 时显示占位。
            """
            clean_id = safe_text(tmdb_id, "")
            if not clean_id:
                return ""
            if media_type == MediaType.TV.value:
                return f"https://www.themoviedb.org/tv/{clean_id}"
            return f"https://www.themoviedb.org/movie/{clean_id}"

        # 数据按时间降序排序，并兼容旧历史中 time 为空的情况。
        historys = sorted(historys, key=lambda x: x.get('time') or "", reverse=True)
        items = []
        for index, history in enumerate(historys, start=1):
            media_type = safe_text(history.get("type"), "未知")
            platform = safe_text(history.get("platformDesc"), "未知")
            items.append({
                "index": index,
                "title": safe_text(history.get("title"), "未命名"),
                "release_info": safe_text(history.get("releaseInfo"), "暂无上线信息"),
                "platform": platform,
                "type": media_type,
                "time": safe_text(history.get("time"), "未知时间"),
                "poster": safe_text(history.get("poster"), ""),
                "tmdb_href": tmdb_href(
                    media_type,
                    history.get("media_id")
                    if normalize_media_source(history.get("media_source")) == MediaSource.TMDB
                    else None,
                ),
            })

        movie_count = sum(1 for item in items if item.get("type") == MediaType.MOVIE.value)
        tv_count = sum(1 for item in items if item.get("type") == MediaType.TV.value)
        platform_count = len({item.get("platform") for item in items if item.get("platform") != "未知"})

        def stat_card(title: str, value: str, color: str) -> dict:
            """
            顶部统计卡片，帮助快速掌握历史记录规模。
            """
            return {
                'component': 'VCol',
                'props': {
                    'cols': 12,
                    'md': 3
                },
                'content': [
                    {
                        'component': 'VCard',
                        'props': {
                            'variant': 'tonal',
                            'color': color,
                            'class': 'pa-2'
                        },
                        'content': [
                            {
                                'component': 'VCardSubtitle',
                                'props': {
                                    'class': 'pb-0'
                                },
                                'text': title
                            },
                            {
                                'component': 'VCardTitle',
                                'props': {
                                    'class': 'text-h6 pt-1'
                                },
                                'text': value
                            }
                        ]
                    }
                ]
            }

        def history_card(item: dict) -> dict:
            """
            订阅历史卡片，保留海报和关键信息，同时压缩卡片高度。
            """
            title_node = {
                'component': 'a' if item.get("tmdb_href") else 'span',
                'props': {
                    'href': item.get("tmdb_href"),
                    'target': '_blank',
                    'class': 'text-decoration-none'
                } if item.get("tmdb_href") else {},
                'text': item.get("title")
            }
            poster_node = {
                'component': 'VImg',
                'props': {
                    'src': item.get("poster"),
                    'height': 132,
                    'width': 88,
                    'aspect-ratio': '2/3',
                    'class': 'rounded flex-shrink-0',
                    'cover': True
                }
            } if item.get("poster") else {
                'component': 'div',
                'props': {
                    'class': 'd-flex align-center justify-center rounded bg-grey-lighten-3 text-caption text-medium-emphasis flex-shrink-0',
                    'style': {
                        'width': '88px',
                        'height': '132px'
                    }
                },
                'text': '无海报'
            }

            return {
                'component': 'VCard',
                'props': {
                    'variant': 'outlined',
                    'class': 'h-100'
                },
                'content': [
                    {
                        'component': 'div',
                        'props': {
                            'class': 'd-flex flex-nowrap ga-3 pa-3'
                        },
                        'content': [
                            poster_node,
                            {
                                'component': 'div',
                                'props': {
                                    'class': 'min-w-0 flex-grow-1'
                                },
                                'content': [
                                    {
                                        'component': 'div',
                                        'props': {
                                            'class': 'text-subtitle-2 font-weight-bold text-truncate mb-2'
                                        },
                                        'content': [title_node]
                                    },
                                    {
                                        'component': 'div',
                                        'props': {
                                            'class': 'd-flex flex-wrap ga-1 mb-2'
                                        },
                                        'content': [
                                            {
                                                'component': 'VChip',
                                                'props': {
                                                    'size': 'x-small',
                                                    'variant': 'tonal',
                                                    'color': 'indigo'
                                                },
                                                'text': item.get("type")
                                            },
                                            {
                                                'component': 'VChip',
                                                'props': {
                                                    'size': 'x-small',
                                                    'variant': 'tonal',
                                                    'color': 'teal'
                                                },
                                                'text': item.get("platform")
                                            }
                                        ]
                                    },
                                    {
                                        'component': 'div',
                                        'props': {
                                            'class': 'text-body-2 mb-1'
                                        },
                                        'text': item.get("release_info")
                                    },
                                    {
                                        'component': 'div',
                                        'props': {
                                            'class': 'text-caption text-medium-emphasis'
                                        },
                                        'text': f"订阅时间：{item.get('time')}"
                                    }
                                ]
                            }
                        ]
                    }
                ]
            }

        page_size = 8
        pages = [items[index:index + page_size] for index in range(0, len(items), page_size)]
        page_items = []
        for page_index, page_records in enumerate(pages, start=1):
            page_items.append({
                'component': 'VWindowItem',
                'content': [
                    {
                        'component': 'div',
                        'props': {
                            'class': 'd-flex justify-space-between align-center mb-2 text-caption text-medium-emphasis'
                        },
                        'content': [
                            {
                                'component': 'span',
                                'text': f"第 {page_index} / {len(pages)} 页"
                            },
                            {
                                'component': 'span',
                                'text': f"本页 {len(page_records)} 条"
                            }
                        ]
                    },
                    {
                        'component': 'div',
                        'props': {
                            'class': 'grid gap-3 grid-info-card'
                        },
                        'content': [history_card(item) for item in page_records]
                    }
                ]
            })

        return [
            {
                'component': 'VRow',
                'props': {
                    'class': 'mb-2'
                },
                'content': [
                    stat_card("订阅记录", f"{len(items)} 条", "primary"),
                    stat_card("电影", f"{movie_count} 条", "deep-orange"),
                    stat_card("剧集/综艺", f"{tv_count} 条", "indigo"),
                    stat_card("来源平台", f"{platform_count} 个", "teal"),
                ]
            },
            {
                'component': 'VWindow',
                'props': {
                    'show-arrows': 'hover'
                },
                'content': page_items
            }
        ]

    def stop_service(self):
        """
        停止服务
        """
        try:
            if self._scheduler:
                self._scheduler.remove_all_jobs()
                if self._scheduler.running:
                    self._event.set()
                    self._scheduler.shutdown()
                    self._event.clear()
                self._scheduler = None
        except Exception as e:
            print(str(e))

    def __update_config(self):
        """
        列新配置
        """

        self.update_config({
            "enabled": self._enabled,
            "cron": self._cron,
            "clear": self._clear,
            "import_original_history": self._import_original_history,
            "onlyonce": self._onlyonce,
            "type": self._type,
            "num": self._num,
            "genres": self._genres,
            "genre_blacklist": self._genre_blacklist,
            "min_year": self._min_year,
            "douban_genres": self._douban_genres,
            "all_enabled": self._all_enabled,
            "tx_enabled": self._tx_enabled,
            "iqy_enabled": self._iqy_enabled,
            "mg_enabled": self._mg_enabled,
            "yk_enabled": self._yk_enabled,
            "all_num": self._all_num,
            "tx_num": self._tx_num,
            "iqy_num": self._iqy_num,
            "mg_num": self._mg_num,
            "yk_num": self._yk_num,
        })

    def __refresh_maoyan(self):
        """
        刷新猫眼榜单数据
        电影获取的url:
        https://piaofang.maoyan.com/dashboard-ajax/movie
        电视剧获取的url:
        {tv_url}?showDate=20240223&seriesType=0&platformType=0
        参数 showDate: 时间具体到天
        参数 seriesType: 代表类型 0: 电视剧 1: 网络剧 2: 综艺 不传递-1代表电视剧+网络剧
        参数 platformType: 代表平台 0 全网 3 腾讯视频 2 爱奇艺 1 优酷 7 芒果 5 搜狐 4 乐视 6 PPTV
        """
        logger.info(f"开始刷新猫眼榜单...")
        # 获取当前日期时间
        current_time = datetime.datetime.now()
        nums = self._num
        #
        history: List[dict] = self.get_data('history') or []
        #
        movie_url = ''
        web_movie_url = ''
        tv_urls = []
        # 获取当前日期时间格式化为字符串
        show_date = datetime.datetime.now(pytz.timezone('Asia/Shanghai')).strftime('%Y%m%d')
        maoyan_url = 'https://piaofang.maoyan.com'
        if 'movie' in self._type:
            movie_url = f'{maoyan_url}/dashboard-ajax/movie'
        if 'web-movie' in self._type:

            web_movie_url = (f'{maoyan_url}/i/api/encrypt/dashboard/webHeatNetData?'
                             f'showDate={show_date}&platformType=3&dateType=0&rankType=0')
        # 0: 电视剧  1: 网络剧 2: 综艺 不传递-1代表电视剧+网络剧
        # 参数 platformType: 代表平台 0 全网 3 腾讯视频 2 爱奇艺 1 优酷 7 芒果
        # 电视剧
        tv_url = f'{maoyan_url}/i/api/encrypt/dashboard/webHeatData'
        if 'web-heat' in self._type:
            # 全网
            if self._all_enabled:
                url = f'{tv_url}?seriesType=0&showDate={show_date}'
                tv_urls.append([url, self._all_num])
            # tx
            if self._tx_enabled:
                url = f'{tv_url}?seriesType=0&platformType=3&showDate={show_date}'
                tv_urls.append([url, self._tx_num])
            # iqy
            if self._iqy_enabled:
                url = f'{tv_url}?seriesType=0&platformType=2&showDate={show_date}'
                tv_urls.append([url, self._iqy_num])
            # mg
            if self._mg_enabled:
                url = f'{tv_url}?seriesType=0&platformType=7&showDate={show_date}'
                tv_urls.append([url, self._mg_num])
            # yk
            if self._yk_enabled:
                url = f'{tv_url}?seriesType=0&platformType=1&showDate={show_date}'
                tv_urls.append([url, self._yk_num])
        # 网剧
        if 'web-tv' in self._type:
            # 全网
            if self._all_enabled:
                url = f'{tv_url}?seriesType=1&showDate={show_date}'
                tv_urls.append([url, self._all_num])
            # tx
            if self._tx_enabled:
                url = f'{tv_url}?seriesType=1&platformType=3&showDate={show_date}'
                tv_urls.append([url, self._tx_num])
            # iqy
            if self._iqy_enabled:
                url = f'{tv_url}?seriesType=1&platformType=2&showDate={show_date}'
                tv_urls.append([url, self._iqy_num])
            # mg
            if self._mg_enabled:
                url = f'{tv_url}?seriesType=1&platformType=7&showDate={show_date}'
                tv_urls.append([url, self._mg_num])
            # yk
            if self._yk_enabled:
                url = f'{tv_url}?seriesType=1&platformType=1&showDate={show_date}'
                tv_urls.append([url, self._yk_num])
        # 综艺
        if 'zongyi' in self._type:
            # 全网
            if self._all_enabled:
                url = f'{tv_url}?seriesType=2&showDate={show_date}'
                tv_urls.append([url, self._all_num])
            # tx
            if self._tx_enabled:
                url = f'{tv_url}?seriesType=2&platformType=3&showDate={show_date}'
                tv_urls.append([url, self._tx_num])
            # iqy
            if self._iqy_enabled:
                url = f'{tv_url}?seriesType=2&platformType=2&showDate={show_date}'
                tv_urls.append([url, self._iqy_num])
            # mg
            if self._mg_enabled:
                url = f'{tv_url}?seriesType=2&platformType=7&showDate={show_date}'
                tv_urls.append([url, self._mg_num])
            # yk
            if self._yk_enabled:
                url = f'{tv_url}?seriesType=2&platformType=1&showDate={show_date}'
                tv_urls.append([url, self._yk_num])
        tv_list = []
        movie_list = []
        try:
            movie_list, tv_list = self.__get_url_info(movie_url, tv_urls, web_movie_url, nums)
        except Exception as e:
            logger.error(f"获取猫眼榜单失败：{e}")
        self.set_sub(movie_list, history, MediaType.MOVIE)
        self.set_sub(tv_list, history, MediaType.TV)
        # 保存历史记录
        self.save_data('history', history)
        logger.info(f"猫眼订阅刷新完成")

    def set_sub(self, addr_list, history, mtype):
        """
        将猫眼榜单条目识别为媒体信息，并添加到 MoviePilot 订阅。
        """
        # 每次执行按 MoviePilot 配置时区重新计算动态年份，不缓存“当年”。
        current_time = datetime.datetime.now(pytz.timezone(settings.TZ))
        try:
            min_year = self.__resolve_min_year(self._min_year, current_time.year)
        except ValueError:
            logger.error(f"猫眼年份：无效年份下限 {self._min_year!r}，请选择不限制、当年或有效年份；本次跳过订阅")
            return
        for addr in addr_list:
            title = "未知标题"
            try:
                title = addr.get('title')
                if not isinstance(title, str) or not title.strip():
                    raise ValueError("缺少有效标题")
                year = self.__release_year(addr.get('releaseInfo'), current_time)
                # 元数据
                meta = MetaInfo(title)
                meta.year = year
                unique_flag = f"maoyanrankplus: {mtype}_{title}_{year}"
                # 检查是否已处理过
                if any(self.__history_unique(h.get("unique")) == unique_flag
                       for h in history if isinstance(h, dict)):
                    continue
                # 匹配媒体信息
                mediainfo: MediaInfo = self.chain.recognize_media(meta=meta, mtype=mtype, cache=False)
                if not mediainfo:
                    logger.warn(f'未识别到媒体信息，标题：{title}，年份：{year}')
                    continue
                # 电影按上映年份；剧集同时考虑跨年更新及新季播出。
                if min_year is not None and not self.__year_allowed(mediainfo, meta, mtype, min_year):
                    continue
                # 在媒体库/订阅查询及任何订阅写入之前进行题材过滤。
                if not self.__genre_allowed(mediainfo, meta, mtype):
                    continue
                # 查询缺失的媒体信息
                exist_flag, _ = self.downloadchain.get_no_exists_info(meta=meta, mediainfo=mediainfo)
                if exist_flag:
                    logger.info(f'{mediainfo.title_year} 媒体库中已存在')
                    continue
                # 判断用户是否已经添加订阅
                if self.subscribechain.exists(mediainfo=mediainfo, meta=meta):
                    logger.info(f'{mediainfo.title_year} 订阅已存在')
                    continue
                # 添加订阅
                season = self.__resolve_tv_subscribe_season(title=title, meta=meta, mediainfo=mediainfo) \
                    if mtype == MediaType.TV else None
                self.subscribechain.add(title=mediainfo.title,
                                        year=mediainfo.year,
                                        mtype=mediainfo.type,
                                        media_source=mediainfo.media_source,
                                        media_id=mediainfo.media_id,
                                        season=season,
                                        exist_ok=True,
                                        username="猫眼订阅 Plus")
                # 存储历史记录
                history.append({
                    "title": title,
                    "releaseInfo": addr.get('releaseInfo'),
                    "platformDesc": addr.get('platformDesc', '未知'),
                    "type": mediainfo.type.value,
                    "year": mediainfo.year,
                    "poster": mediainfo.get_poster_image(),
                    "overview": mediainfo.overview,
                    "media_source": mediainfo.media_source.value,
                    "media_id": str(mediainfo.media_id),
                    "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "unique": unique_flag
                })
            except Exception as e:
                logger.error(f"猫眼{mtype.value}条目 {title} 处理失败，继续处理下一条：{e}")

    @staticmethod
    def __parse_year(value) -> int | None:
        """只接受明确的四位年份，不猜测未知或不规范的元数据。"""
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, str)):
            text = str(value).strip()
            if re.fullmatch(r"[1-9][0-9]{3}", text):
                return int(text)
        return None

    @classmethod
    def __resolve_min_year(cls, value, current_year: int) -> int | None:
        """留空不限；动态模式每次运行求值；其他输入必须为四位年份。"""
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if isinstance(value, str) and value.strip().casefold() in ("当年", "current"):
            return current_year
        year = cls.__parse_year(value)
        if year is None:
            raise ValueError("无效年份")
        return year

    @classmethod
    def __air_date_year(cls, value) -> int | None:
        """仅接受明确年份或有效 ISO 播出日期。"""
        year = cls.__parse_year(value)
        if year is not None:
            return year
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            return None
        try:
            return datetime.date.fromisoformat(value).year
        except ValueError:
            return None

    @classmethod
    def __tv_air_years(cls, data) -> set:
        """从剧集或季详情提取首播、最后播出及已公布更新日期。"""
        if not isinstance(data, dict):
            return set()
        years = set()

        def add(value):
            year = cls.__air_date_year(value)
            if year is not None:
                years.add(year)

        for key in ("first_air_date", "last_air_date", "air_date", "release_date"):
            add(data.get(key))
        for key in ("last_episode_to_air", "next_episode_to_air"):
            episode = data.get(key)
            if isinstance(episode, dict) and cls.__safe_int(episode.get("season_number")) != 0:
                add(episode.get("air_date"))
        episodes = data.get("episodes")
        for episode in episodes if isinstance(episodes, (list, tuple)) else ():
            if isinstance(episode, dict) and cls.__safe_int(episode.get("season_number")) != 0:
                add(episode.get("air_date"))
        seasons = data.get("seasons")
        for season in seasons if isinstance(seasons, (list, tuple)) else ():
            if isinstance(season, dict) and (cls.__safe_int(season.get("season_number")) or 0) > 0:
                # 排除特别篇（第 0 季），只匹配常规剧集。
                years.update(cls.__tv_air_years(season))
        return years

    @classmethod
    def __has_last_air_date(cls, data) -> bool:
        if not isinstance(data, dict):
            return False
        if cls.__air_date_year(data.get("last_air_date")) is not None:
            return True
        last = data.get("last_episode_to_air")
        return (isinstance(last, dict) and cls.__safe_int(last.get("season_number")) != 0
                and cls.__air_date_year(last.get("air_date")) is not None)

    def __year_allowed(self, mediainfo: MediaInfo, meta: MetaInfo, mtype: MediaType, min_year: int) -> bool:
        """剧集只要首播或明确的常规更新/新季日期达标即可通过。"""
        media_year = self.__parse_year(getattr(mediainfo, "year", None))
        if media_year is not None and media_year >= min_year:
            return True
        years = {media_year} if media_year is not None else set()
        if mtype == MediaType.TV:
            tmdb = getattr(mediainfo, "tmdb_info", None)
            local = {key: getattr(mediainfo, key, None) for key in (
                "first_air_date", "last_air_date", "release_date",
                "last_episode_to_air", "next_episode_to_air"
            )}
            local["seasons"] = getattr(mediainfo, "season_info", None)
            years.update(self.__tv_air_years(local))
            years.update(self.__tv_air_years(tmdb))
            season_years = getattr(mediainfo, "season_years", None)
            if isinstance(season_years, dict):
                for number, value in season_years.items():
                    if (self.__safe_int(number) or 0) > 0:
                        year = self.__parse_year(value)
                        if year is not None:
                            years.add(year)

            if any(year >= min_year for year in years):
                logger.info(f"猫眼年份：{mediainfo.title} 首播较早，但播出/更新年份 {max(years)} 达标")
                return True

            # 识别结果不一定包含最后一集播出日期（例如豆瓣主源），补查完整 TMDB 剧集详情。
            if not self.__has_last_air_date(tmdb) and not self.__has_last_air_date(local):
                try:
                    tmdbid = getattr(mediainfo, "tmdb_id", None)
                    year = getattr(mediainfo, "year", None)
                    imdbid = getattr(mediainfo, "imdb_id", None)
                    info = None
                    if tmdbid:
                        info = self.chain.tmdb_info(tmdbid=int(tmdbid), mtype=MediaType.TV)
                    elif imdbid or year:
                        info = self.chain.match_tmdbinfo(name=mediainfo.title, mtype=MediaType.TV,
                                                         year=str(year) if year else None, season=None,
                                                         imdbid=imdbid)
                        # 匹配返回的简要信息可能没有最近一集，按确定的 TMDB ID 补充完整剧集详情。
                        if (isinstance(info, dict) and info.get("id")
                                and not self.__has_last_air_date(info)
                                and not any(y >= min_year for y in self.__tv_air_years(info))):
                            years.update(self.__tv_air_years(info))
                            info = self.chain.tmdb_info(tmdbid=int(info["id"]), mtype=MediaType.TV)
                    years.update(self.__tv_air_years(info))
                except Exception as err:
                    logger.warning(f"猫眼年份：{mediainfo.title} TMDB 播出日期补查失败：{err}")
            if any(year >= min_year for year in years):
                logger.info(f"猫眼年份：{mediainfo.title} 首播较早，但播出/更新年份 {max(years)} 达标")
                return True

        logger.info(f"猫眼年份：{mediainfo.title} 跳过，已知年份 {max(years) if years else '未知'}，要求 {min_year} 年及以后")
        return False

    def __genre_allowed(self, mediainfo: MediaInfo, meta: MetaInfo, mtype: MediaType) -> bool:
        """合并明确题材；先排除黑名单，再匹配白名单，不改变订阅身份。"""
        selected = selected_genres(self._genres)
        excluded = selected_genres(self._genre_blacklist)
        if not selected and not excluded:
            return True

        actual = media_genres(mediainfo)
        if self._douban_genres:
            year = getattr(mediainfo, "year", None)
            imdbid = getattr(mediainfo, "imdb_id", None)
            # 白名单已命中也须补查另一来源，避免漏掉黑名单题材。
            if not source_genres(mediainfo, "douban"):
                try:
                    doubanid = getattr(mediainfo, "douban_id", None)
                    if doubanid:
                        info = self.chain.douban_info(doubanid=str(doubanid), mtype=mtype)
                    elif imdbid or year:
                        info = self.chain.match_doubaninfo(
                            name=mediainfo.title, imdbid=imdbid, mtype=mtype,
                            year=str(year) if year else None, season=meta.begin_season,
                        )
                    else:
                        info = None
                    actual.update(raw_genres(info))
                except Exception as err:
                    logger.warning(f"猫眼题材：{mediainfo.title} 豆瓣补充失败：{err}")

            if not source_genres(mediainfo, "tmdb"):
                try:
                    tmdbid = getattr(mediainfo, "tmdb_id", None)
                    if tmdbid:
                        # 使用剧集级题材，季详情通常没有 genres。
                        info = self.chain.tmdb_info(tmdbid=int(tmdbid), mtype=mtype)
                    elif imdbid or year:
                        info = self.chain.match_tmdbinfo(
                            name=mediainfo.title, mtype=mtype,
                            year=str(year) if year else None,
                            season=meta.begin_season, imdbid=imdbid,
                        )
                    else:
                        info = None
                    actual.update(raw_genres(info, tmdb=True))
                except Exception as err:
                    logger.warning(f"猫眼题材：{mediainfo.title} TMDB 补充失败：{err}")

        blocked = blacklist_hits(excluded, actual)
        if blocked:
            logger.info(f"猫眼题材：{mediainfo.title} 跳过，命中黑名单 {sorted(blocked)}，实际 {sorted(actual)}")
            return False
        if matches_genres(selected, actual):
            logger.info(f"猫眼题材：{mediainfo.title} 通过筛选，实际 {sorted(actual) or ['未知']}")
            return True
        logger.info(f"猫眼题材：{mediainfo.title} 跳过，实际 {sorted(actual) or ['未知']}，白名单 {sorted(selected)}")
        return False

    @staticmethod
    def __release_year(release_info, current_time: datetime.datetime) -> int | None:
        """仅从明确上映日期或已上映天数推算年份；缺失和未知文案保留未知年份。"""
        if not isinstance(release_info, str):
            return None
        release_info = release_info.strip()
        if release_info in ("上映首日", "上线首日", "开播首日", "今日上映", "今日上线", "今日开播"):
            return current_time.year
        date_match = re.match(r"^(\d{4})[-年/.](\d{1,2})[-月/.](\d{1,2})(?!\d)", release_info)
        days_match = re.fullmatch(r"(?:上映|上线|开播)\s*(\d+)\s*天", release_info)
        try:
            if date_match:
                return datetime.date(*(int(part) for part in date_match.groups())).year
            if days_match:
                return (current_time - datetime.timedelta(days=int(days_match.group(1)))).year
        except (ValueError, OverflowError):
            # 上游可能包含非法日期或异常大的天数，不应阻断媒体识别。
            return None
        return None

    @staticmethod
    def __safe_int(value) -> int | None:
        """
        将季号字段安全转换为整数，转换失败时返回空值。
        """
        try:
            if value is None or value == "":
                return None
            return int(value)
        except (TypeError, ValueError):
            return None

    @classmethod
    def __get_season_number(cls, season_info) -> int | None:
        """
        从 TMDB 季信息对象或字典中提取有效季号。
        """
        if isinstance(season_info, dict):
            return cls.__safe_int(season_info.get("season_number"))
        return cls.__safe_int(getattr(season_info, "season_number", None))

    @classmethod
    def __latest_season_from_info(cls, season_infos) -> int | None:
        """
        从 TMDB 季列表中过滤第 0 季后取最新季号。
        """
        seasons = []
        for season_info in season_infos or []:
            season = cls.__get_season_number(season_info)
            if season is not None and season > 0:
                seasons.append(season)
        return max(seasons) if seasons else None

    @classmethod
    def __latest_season_from_media_seasons(cls, seasons) -> int | None:
        """
        从 MediaInfo.seasons 的季号键中过滤第 0 季后取最新季号。
        """
        season_numbers = []
        for season in (seasons or {}).keys():
            season_number = cls.__safe_int(season)
            if season_number is not None and season_number > 0:
                season_numbers.append(season_number)
        return max(season_numbers) if season_numbers else None

    def __latest_tmdb_season(self, mediainfo: MediaInfo) -> int | None:
        """
        查询 TMDB 或识别结果中的季信息，返回最新的有效季号。
        """
        tmdb_media_id = (
            mediainfo.media_id
            if normalize_media_source(mediainfo.media_source) == MediaSource.TMDB
            else None
        )
        if tmdb_media_id:
            try:
                latest_season = self.__latest_season_from_info(
                    TmdbChain().tmdb_seasons(tmdbid=tmdb_media_id)
                )
                if latest_season:
                    return latest_season
            except Exception as err:
                logger.warn(f"查询 TMDB 季信息失败，标题：{getattr(mediainfo, 'title', '')}，错误：{err}")

        latest_season = self.__latest_season_from_info(getattr(mediainfo, "season_info", None))
        if latest_season:
            return latest_season

        latest_season = self.__latest_season_from_media_seasons(getattr(mediainfo, "seasons", None))
        if latest_season:
            return latest_season

        return self.__safe_int(getattr(mediainfo, "number_of_seasons", None))

    def __resolve_tv_subscribe_season(self, title: str, meta: MetaInfo, mediainfo: MediaInfo) -> int | None:
        """
        决定猫眼剧集订阅季号：标题显式季号优先，否则使用 TMDB 最新季。
        """
        if meta.begin_season:
            return meta.begin_season

        latest_season = self.__latest_tmdb_season(mediainfo=mediainfo)
        if latest_season:
            meta.begin_season = latest_season
            logger.info(f"猫眼标题 {title} 未指定季号，按 TMDB 最新季 S{latest_season:02d} 订阅")
            return latest_season

        return None

    def __get_url_info(self, movie_url, tv_urls, web_movie_url, num=10):
        """复用一个官网浏览器会话获取榜单，页面校验失败仅影响对应来源。"""
        movies_list = []
        tv_list = []
        sources = []
        if movie_url:
            sources.append((movie_url, num, '电影票房榜单', 'movieList', 'movieInfo', 'movieName', movies_list))
        if web_movie_url:
            sources.append((web_movie_url, num, '网络电影榜单', 'dataList', None, 'movieName', movies_list))
        for tv_url, tv_num in tv_urls:
            sources.append((tv_url, tv_num, '剧集热度榜单', 'dataList', 'seriesInfo', 'name', tv_list))
        if not sources:
            return movies_list, tv_list

        processed = set()

        def collect(page=None):
            """按来源隔离请求；浏览器收尾异常时避免重复请求已经处理的榜单。"""
            headers = {'User-Agent': self.get_random_user_agent()}
            cookies = {}
            if page is not None:
                headers['User-Agent'] = page.evaluate('navigator.userAgent')
                cookies = {cookie['name']: cookie['value'] for cookie in page.context.cookies()}
            for index, (url, limit, name, data_key, info_key, title_key, target) in enumerate(sources):
                if index in processed:
                    continue
                processed.add(index)
                source = f"{name}（{url}）"
                try:
                    if page is not None and '/i/api/encrypt/dashboard/' in url:
                        payload = self.__request_browser_json(page, url)
                        if url == web_movie_url and isinstance(payload, dict) and payload.get('status') is False:
                            calendar = payload.get('calendarNet')
                            latest = calendar.get('selectMaxDate') if isinstance(calendar, dict) else None
                            if isinstance(latest, str):
                                latest = latest.replace('-', '')
                                if re.fullmatch(r'\d{8}', latest):
                                    datetime.datetime.strptime(latest, '%Y%m%d')
                                    parts = urlsplit(url)
                                    query = dict(parse_qsl(parts.query))
                                    if latest != query.get('showDate'):
                                        query['showDate'] = latest
                                        retry_url = urlunsplit(parts._replace(query=urlencode(query)))
                                        logger.info(f"猫眼网络电影榜单暂未提供当日数据，重试最新可用日期 {latest}")
                                        payload = self.__request_browser_json(page, retry_url)
                    else:
                        response = RequestUtils().get_res(url, cookies=cookies, headers=headers)
                        if response is None:
                            raise ValueError("未收到有效响应")
                        response.raise_for_status()
                        payload = response.json()
                    container = payload.get(data_key) if isinstance(payload, dict) else None
                    data = container.get('list') if isinstance(container, dict) else None
                    if not isinstance(data, list):
                        raise ValueError(f"响应缺少有效的 {data_key}.list 榜单列表")
                    items = self.__parse_rank_items(data, limit, info_key, title_key, source)
                    target.extend(items)
                    logger.info(f"猫眼{source}获取到 {len(items)} 条有效记录")
                except Exception as err:
                    logger.error(f"猫眼{source}获取失败，继续处理其他榜单：{err}")

        try:
            self.__with_browser(collect)
        except Exception as err:
            logger.warning(f"猫眼浏览器会话异常：{err}")
        if len(processed) < len(sources):
            logger.warning("猫眼浏览器不可用，将继续无 Cookie 请求未处理榜单，热度接口可能拒绝访问")
            collect()

        # 同一剧集可能出现在多个平台，保留原有按标题去重的行为。
        return movies_list, list({item['title']: item for item in tv_list}.values())

    @staticmethod
    def __request_browser_json(page, url):
        """在官网页面内请求当前接口，由网站自身脚本维护会话与请求校验信息。"""
        return page.evaluate("""async url => {
            const controller = new AbortController();
            const timer = setTimeout(() => controller.abort(), 15000);
            try {
                const headers = {Accept: 'application/json, text/plain, */*'};
                for (const [name, key] of [['csrf', 'uid'], ['deviceId', 'uuid'], ['channelId', 'channelId']]) {
                    const value = document.querySelector(`meta[name="${name}"]`)?.content;
                    if (value) headers[key] = value;
                }
                const response = await fetch(url, {
                    headers, credentials: 'same-origin', signal: controller.signal,
                });
                if (!response.ok) throw new Error(`HTTP ${response.status} ${response.statusText}`);
                return await response.json();
            } finally {
                clearTimeout(timer);
            }
        }""", url)

    @staticmethod
    def __parse_rank_items(data, limit, info_key, title_key, source) -> List[dict]:
        """仅解析配置排名范围内的条目，保留同榜有效数据并记录坏条目的位置。"""
        items = []
        for rank, item in enumerate(data[:limit], start=1):
            try:
                if not isinstance(item, dict):
                    raise ValueError("条目不是对象")
                info = item.get(info_key) if info_key else item
                if not isinstance(info, dict):
                    raise ValueError("缺少媒体详情")
                title = info.get(title_key)
                if not isinstance(title, str) or not title.strip():
                    raise ValueError("缺少有效标题")
                items.append({
                    "title": title.strip(),
                    "releaseInfo": info.get('releaseInfo'),
                    "platformDesc": info.get('platformDesc'),
                })
            except (TypeError, ValueError) as err:
                logger.warning(f"猫眼{source}第 {rank} 条数据无效，跳过该条目：{err}")
        return items

    @staticmethod
    def get_random_user_agent():
        """从桌面浏览器标识中选择请求头。"""
        user_agents = [
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36 Edg/121.0.0.0",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36 Edg/121.0.0.0",
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
        ]
        return random.choice(user_agents)

    @staticmethod
    def __with_browser(callback):
        """先加载官网校验脚本，再在同一上下文内获取各榜单并可靠释放浏览器。"""
        context = launch_browser_context(headless=True)
        page = None
        try:
            page = context.new_page()
            page.goto('https://piaofang.maoyan.com/dashboard/web-heat',
                      wait_until='load', timeout=30000)
            return callback(page)
        finally:
            try:
                if page is not None:
                    page.close()
            finally:
                context.close()

