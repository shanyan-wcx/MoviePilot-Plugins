"""Genre matching for MaoyanRankPlus; no dependencies on the host."""
import re
import unicodedata

# TMDB movie and television genre IDs. Do not equate 剧情 with 爱情.
TMDB_GENRES = {
    28: "动作", 12: "冒险", 16: "动画", 35: "喜剧", 80: "犯罪",
    99: "纪录片", 18: "剧情", 10751: "家庭", 14: "奇幻",
    36: "历史", 27: "恐怖", 10402: "音乐", 9648: "悬疑",
    10749: "爱情", 878: "科幻", 10770: "电视电影", 53: "惊悚",
    10752: "战争", 37: "西部", 10759: "动作冒险", 10762: "儿童",
    10763: "新闻", 10764: "真人秀", 10765: "科幻奇幻", 10766: "肥皂剧",
    10767: "脱口秀", 10768: "战争政治",
}
ALIASES = {
    "action": "动作", "adventure": "冒险", "animation": "动画",
    "comedy": "喜剧", "crime": "犯罪", "documentary": "纪录片",
    "drama": "剧情", "family": "家庭", "fantasy": "奇幻",
    "history": "历史", "horror": "恐怖", "music": "音乐",
    "mystery": "悬疑", "romance": "爱情", "romantic": "爱情",
    "science fiction": "科幻", "sci-fi": "科幻", "tv movie": "电视电影",
    "thriller": "惊悚", "war": "战争", "western": "西部",
    "action & adventure": "动作冒险", "kids": "儿童", "news": "新闻",
    "reality": "真人秀", "sci-fi & fantasy": "科幻奇幻", "soap": "肥皂剧",
    "talk": "脱口秀", "war & politics": "战争政治",
    "动作与冒险": "动作冒险", "动作和冒险": "动作冒险",
    "科幻与奇幻": "科幻奇幻", "科幻和奇幻": "科幻奇幻",
    "战争与政治": "战争政治", "战争和政治": "战争政治",
    "纪录": "纪录片", "言情": "爱情", "愛情": "爱情", "劇情": "剧情",
    "懸疑": "悬疑", "古裝": "古装", "武俠": "武侠", "歷史": "历史",
    "喜劇": "喜剧", "動作": "动作", "動畫": "动画", "紀錄片": "纪录片",
}
# Composite TMDB genres also satisfy the corresponding individual genres.
COMPOSITES = {
    "动作冒险": {"动作", "冒险"},
    "科幻奇幻": {"科幻", "奇幻"},
    "战争政治": {"战争", "政治"},
}
GENRE_OPTIONS = [
    "爱情", "古装", "武侠", "奇幻", "剧情", "喜剧", "悬疑", "家庭",
    "犯罪", "动作", "冒险", "科幻", "历史", "战争", "传记", "音乐",
    "运动", "恐怖", "惊悚", "动画", "纪录片", "真人秀", "脱口秀",
    "儿童", "西部", "政治", "动作冒险", "科幻奇幻", "战争政治",
    "肥皂剧", "新闻", "电视电影",
]


def _normalize(value):
    if not isinstance(value, str):
        return ""
    value = unicodedata.normalize("NFKC", value).strip().casefold()
    return ALIASES.get(value, value)


def _tokens(value):
    """Accept strings and genre-name objects, not arbitrary metadata text."""
    if isinstance(value, str):
        for part in re.split(r"[,，、;；/|\n]+", value):
            normalized = _normalize(part)
            if normalized:
                yield normalized
    elif isinstance(value, dict):
        yield from _tokens(value.get("name") or value.get("title"))
    elif isinstance(value, (list, tuple, set)):
        for part in value:
            yield from _tokens(part)


def selected_genres(value):
    return set(_tokens(value))


def _tmdb_ids(value):
    if isinstance(value, (list, tuple, set)):
        for item in value:
            try:
                genre = TMDB_GENRES.get(int(item))
            except (TypeError, ValueError):
                continue
            if genre:
                yield genre


def raw_genres(info, tmdb=False):
    if not isinstance(info, dict):
        return set()
    values = set(_tokens(info.get("genres")))
    if tmdb:
        values.update(_tmdb_ids(info.get("genre_ids")))
        genres = info.get("genres")
        if isinstance(genres, list):
            values.update(_tmdb_ids([g.get("id") for g in genres if isinstance(g, dict)]))
    return values


def media_genres(media):
    values = set(_tokens(getattr(media, "genres", None)))
    values.update(raw_genres(getattr(media, "douban_info", None)))
    tmdb_info = getattr(media, "tmdb_info", None)
    values.update(raw_genres(tmdb_info, tmdb=True))
    # Only translate numeric IDs when they are TMDB IDs, not another provider's IDs.
    source = getattr(media, "media_source", None)
    source = getattr(source, "value", source)
    if source in ("tmdb", "themoviedb") or (not source and getattr(media, "tmdb_id", None)):
        values.update(_tmdb_ids(getattr(media, "genre_ids", None)))
    return values


def expanded_genres(values):
    result = set(values)
    for genre in values:
        result.update(COMPOSITES.get(genre, ()))
    return result


def matches_genres(selected, actual):
    """OR among the selected genres; empty configuration remains unrestricted."""
    return not selected or bool(set(selected) & expanded_genres(actual))

def source_genres(media, provider):
    """Return genres already known to belong to the requested provider."""
    source = getattr(media, "media_source", None)
    source = getattr(source, "value", source)
    source = "tmdb" if source == "themoviedb" else source
    values = raw_genres(getattr(media, f"{provider}_info", None), tmdb=provider == "tmdb")
    if source == provider:
        values.update(_tokens(getattr(media, "genres", None)))
    if provider == "tmdb" and (source == "tmdb" or (not source and getattr(media, "tmdb_id", None))):
        values.update(_tmdb_ids(getattr(media, "genre_ids", None)))
    return values


def blacklist_hits(excluded, actual):
    """Do not infer a forbidden individual genre from an ambiguous TMDB composite.

    If all of a composite's components are excluded, the composite is blocked.
    An explicit genre from either provider always takes priority.
    """
    excluded = set(excluded)
    hits = excluded & set(actual)
    for genre in actual:
        components = COMPOSITES.get(genre)
        if components and components <= excluded:
            hits.add(genre)
    return hits
