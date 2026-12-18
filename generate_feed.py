import hashlib
import json
import os
import traceback
from datetime import UTC, datetime
from typing import Dict, List, Optional

import httpx
import pycountry
import pytz
import yaml
from feedgen.feed import FeedGenerator

GENSHIN_DEFAULT_AUTHOR = "Genshin Impact communication team"
HTTP_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "User-Agent": "Mozilla/5.0 (compatible; Genshin-feed; "
    "+https://github.com/themimitoof/genshin-feed)",
}
LANG_LABELS = {
    "zh-cn": "Chinese (Simplified)",
    "zh-tw": "Chinese (Traditional)",
}
COUNTRY_EMOJIS = {
    "zh-cn": "🇨🇳",
    "zh-tw": "🇹🇼",
    "en": "🇺🇸",
    "fr": "🇫🇷",
    "zh": "🇨🇳",
    "de": "🇩🇪",
    "es": "🇪🇸",
    "id": "🇮🇩",
    "it": "🇮🇹",
    "ja": "🇯🇵",
    "ko": "🇰🇷",
    "pt": "🇵🇹",
    "ru": "🇷🇺",
    "th": "🇹🇭",
    "tr": "🇹🇷",
    "vi": "🇻🇳",
    "default": "🌐",
}


def get_source(config: dict, lang: str) -> dict:
    """
    Return the source (API endpoint and website links) to use for the given lang.
    """

    source_name = config.get("langSources", {}).get(lang, "global")
    return config["sources"][source_name]


def generate_feed(category: str, lang: str, source: dict) -> FeedGenerator:
    """
    Generate a feed for the given lang and category.
    """

    news_link = source["newsLink"].format(lang=lang)

    feed = FeedGenerator()
    feed.id(news_link)
    feed.title("Genshin Impact %s - %s" % (lang.upper(), category))
    feed.author({"name": GENSHIN_DEFAULT_AUTHOR})
    feed.link({"href": news_link, "rel": "self"})
    feed.generator("Genshin-feed: https://github.com/themimitoof/genshin-feed")
    feed.icon(icon=source["favicon"])
    feed.image(url=source["favicon"])
    feed.language(lang)
    feed.description("%s feed of Genshin Impact in %s" % (category, lang))

    return feed


def fetch_posts(
    source: dict, post_per_pages: int, channel_id: int, locale: str
) -> List[Dict]:
    """
    Fetch the latest posts from Mihoyo for the given channel.

    Only the first page is fetched: the full history contains thousands of posts.
    """

    params = {
        "iAppId": source["appId"],
        "iChanId": channel_id,
        "iPageSize": post_per_pages,
        "iPage": 1,
        "sLangKey": locale,
    }
    resp = httpx.get(source["url"], params=params, headers=HTTP_HEADERS, timeout=15.0)

    if resp.status_code != 200 or not resp.headers.get("Content-Type", "").startswith(
        "application/json"
    ):
        raise Exception(
            "Unable to fetch articles: HTTP %d on %s" % (resp.status_code, resp.url)
        )

    payload = resp.json()
    if payload.get("retcode") != 0 or not payload.get("data"):
        raise Exception(
            "Unable to fetch articles: %r on %s" % (payload.get("message"), resp.url)
        )

    posts = payload["data"]["list"]
    posts.sort(key=lambda d: d["dtStartTime"])
    return posts


def extract_banner(post: dict) -> Optional[str]:
    """
    Extract the banner URL from the ``sExt`` field of a post.

    Global posts use a ``banner`` key while posts from the Chinese website use
    ``<channel_id>_<n>`` keys.
    """

    try:
        external_medias = json.loads(post.get("sExt") or "{}")
    except ValueError:
        return None

    if not isinstance(external_medias, dict):
        return None

    candidates = [external_medias.get("banner")] + [
        v for k, v in sorted(external_medias.items()) if k != "banner"
    ]

    for medias in candidates:
        if isinstance(medias, list):
            for media in medias:
                if isinstance(media, dict) and media.get("url"):
                    return media["url"]

    return None


def generate_feed_entry(
    feed: FeedGenerator,
    post: dict,
    lang: str,
    category: str,
    timezone: str,
    source: dict,
) -> Dict:
    """
    Generate a ``post_info`` dict that contains all the informations needed to create a
    post and generate the entry in the feed.
    """

    if "_generated_post_info" in post:
        post_info = post
    else:
        published_at = datetime.strptime(post["dtStartTime"], "%Y-%m-%d %H:%M:%S")
        published_at = pytz.timezone(timezone).localize(published_at)
        post_id = post["iInfoId"]
        post_info = {
            "id": str(post_id),
            "title": post["sTitle"],
            "author": post.get("sAuthor") or GENSHIN_DEFAULT_AUTHOR,
            "link": source["articleLink"].format(lang=lang, id=post_id),
            "intro": post.get("sIntro") or "No summary available.",
            "published": published_at,
            "category": category,
            "_generated_post_info": True,
        }

        # Get the banner/thumbnail of the post
        banner = extract_banner(post)
        if banner:
            post_info["banner"] = banner

        # Generate the content
        content = str()

        if "banner" in post_info:
            content = '<img src="%s"><br/><br/>' % post_info["banner"]

        if post_info["intro"]:
            intro = post_info["intro"]
            content += f"{intro}<br/><br/>"

        content += 'Read more on <a href="%s">%s</a>.' % (
            post_info["link"],
            post_info["title"],
        )

        post_info["content"] = content

    # Generate the feed entry
    fp = feed.add_entry()
    fp.id(post_info["id"])
    fp.title(post_info["title"])
    fp.link(href=post_info["link"])
    fp.summary(post_info["intro"])
    fp.description(post_info["intro"])
    fp.content(content=post_info["content"], type="CDATA")
    fp.published(post_info["published"])
    fp.updated(post_info["published"])

    return post_info


def get_lang_label(lang: str) -> str:
    if lang in LANG_LABELS:
        return LANG_LABELS[lang]

    language = pycountry.languages.get(alpha_2=lang.split("-")[0])
    return language.name if language else lang


def get_lang_emoji(lang: str) -> str:
    return COUNTRY_EMOJIS.get(
        lang, COUNTRY_EMOJIS.get(lang.split("-")[0], COUNTRY_EMOJIS["default"])
    )


def update_manifest(type_: str, lang: str, category: str) -> None:
    """
    Update the manifest file ``last-updates.json`` used by static page generator for
    generating the last updates table.
    """

    path = "feed/last-updates.json"
    date_now = datetime.now(UTC).replace(tzinfo=None).isoformat()

    if not os.path.exists(path):
        with open(path, "w") as manifest_file:
            manifest = {
                lang: {
                    "lang_label": get_lang_label(lang),
                    "emoji": get_lang_emoji(lang),
                    "feeds": {
                        category: [{"type": type_, "updated_at": date_now}],
                    },
                }
            }

            manifest_file.write(json.dumps(manifest, indent=4))
    else:
        with open(path, "r+") as manifest_file:
            manifest = json.loads(manifest_file.read())

            if lang not in manifest:
                manifest[lang] = {
                    "lang_label": get_lang_label(lang),
                    "emoji": get_lang_emoji(lang),
                    "feeds": {},
                }

            if category not in manifest[lang]["feeds"]:
                manifest[lang]["feeds"][category] = []

            feed_found = False
            for idx, feed in enumerate(manifest[lang]["feeds"][category]):
                if feed["type"] == type_:
                    manifest[lang]["feeds"][category][idx]["updated_at"] = date_now
                    feed_found = True
                    break

            if not feed_found:
                manifest[lang]["feeds"][category].append(
                    {"type": type_, "updated_at": date_now}
                )

            manifest_file.truncate(0)
            manifest_file.seek(0)
            manifest_file.writelines(json.dumps(manifest, indent=4))


def check_feed_need_update(feed: FeedGenerator, type_: str, file_path: str) -> bool:
    """
    Calculate the checksum between the freshly generated feed and the actual one and
    check if an update is required.

    Return True if a update is needed, otherwise, it returns False.

    TODO: Do the check without the ``<update>`` (atom)/``<lastBuildDate>`` (RSS) fields.
    """

    # Check if the file exists
    if not os.path.exists(file_path):
        return True

    current_feed_checksum = None
    generated_feed_checksum = None

    # Calculate the newly generated feed checksum
    if type_ == "rss":
        feed_bytes = feed.rss_str(pretty=True)
    elif type_ == "atom":
        feed_bytes = feed.atom_str(pretty=True)
    else:
        return True

    generated_feed_checksum = hashlib.sha256(feed_bytes).hexdigest()

    # Calculate the actual feed checksum
    with open(file_path, "rb") as feed_file:
        current_feed_checksum = hashlib.sha256(feed_file.read()).hexdigest()

    return current_feed_checksum != generated_feed_checksum


def generate_feed_files(feed: FeedGenerator, lang: str, category: str) -> None:
    """
    Generate all feed files and execute the ``update_manifest`` method.
    """
    file_path = f"feed/rss-{lang}-{category}.xml"

    if not check_feed_need_update(feed, "rss", file_path):
        print(
            "Feed %r in %r doesn't not need an update. Skiping it." % (category, lang)
        )
        return

    feed.rss_file(file_path, pretty=True)
    update_manifest("rss", lang, category)

    file_path = f"feed/atom-{lang}-{category}.xml"
    feed.atom_file(file_path, pretty=True)
    update_manifest("atom", lang, category)


def generate_all_feeds() -> None:
    """
    Main method that generate all feeds by calling Mihoyo endpoints.
    """

    with open("feed.yml", "r") as conffile:
        config = yaml.load(conffile, Loader=yaml.UnsafeLoader)

    updated_feeds = 0
    feeds_errors = 0

    # Generate a feed for each category
    for lang, feeds in config["feeds"].items():
        all_posts = []
        source = get_source(config, lang)

        for category, channel_id in feeds.items():
            print("Generating feed %r for %r" % (category, lang))

            try:
                timezone = config["timezones"].get(lang, "UTC")
                locale = config["locales"].get(lang, lang)
                feed = generate_feed(category, lang, source)
                posts = fetch_posts(source, config["perPage"], channel_id, locale)

                for post in posts:
                    post_info = generate_feed_entry(
                        feed, post, lang, category, timezone, source
                    )
                    all_posts.append(post_info)

                generate_feed_files(feed, lang, category)
                updated_feeds += 1
            except Exception:
                print("Unable to generate the feed in %r for %r" % (lang, category))
                traceback.print_exc()
                feeds_errors += 1

        # Generate a feed that aggregate all feeds
        category = "all-articles"

        try:
            print("Generating feed %r for %r" % (category, lang))
            timezone = config["timezones"].get(lang, "UTC")
            feed = generate_feed(category, lang, source)

            # Sort, dedup and generate the all-articles feed
            all_posts.sort(key=lambda d: d["published"])
            post_ids = []

            for post in all_posts:
                if post["id"] in post_ids:
                    continue

                generate_feed_entry(feed, post, lang, category, timezone, source)
                post_ids.append(post["id"])

            generate_feed_files(feed, lang, category)
            updated_feeds += 1
        except Exception:
            print("Unable to generate the feed in %r for %r" % (lang, category))
            traceback.print_exc()
            feeds_errors += 1

    print(
        "Generation of the feeds is now finished. %r have been updated, %r are errored."
        % (updated_feeds, feeds_errors)
    )


if __name__ == "__main__":
    generate_all_feeds()
