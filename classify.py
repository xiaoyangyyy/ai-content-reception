"""Label the local corpus and write GitHub-sized JSONL parts.

Disclosure comes from the creator's own text when we have it. Reaction
labels are keyword matches, and one record can carry more than one.
Image rows keep their scores and are not treated as written reactions.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CORPUS = Path(r"D:\qu\q")
PART_LIMIT = 90 * 1024 * 1024

DENY = re.compile(
    r"(do not|does not|don't|did not|never use|never intentionally|"
    r"no generative ai|no ai-generated|not use generative|"
    r"没有使用|未使用|不使用|并未使用)",
    re.I,
)
ADMIT = re.compile(
    r"(have used|has used|we used|i used|was used|were used|used to|"
    r"we use|i use|ai-assisted|generated with|tools were used|with ai tools|"
    r"ai tools|deepl|使用了|借助|用于)",
    re.I,
)
TAG_RE = re.compile(r"<[^>]+>")
SENT_RE = re.compile(r"[.\n;。；]")
REACTIONS = (
    (
        "reject_ai",
        re.compile(
            r"(ai slop|\bslop\b|ban ai|anti-?ai|against (?:generative )?ai|"
            r"hate (?:generative )?ai|stop using ai|no more ai|"
            r"反对\s*ai|抵制\s*ai|讨厌\s*ai|反\s*ai|不要\s*ai|拒绝\s*ai)",
            re.I,
        ),
    ),
    (
        "reject_quality",
        re.compile(
            r"(uncanny|unnatural|soulless|generic ai|looks (?:fake|wrong|off)|"
            r"low[- ]quality|一眼\s*ai|不自然|生硬|塑料感|质量差|太假|不好看|粗糙)",
            re.I,
        ),
    ),
    (
        "reject_ethics",
        re.compile(
            r"(copyright|stolen|theft|plagiar|training data|"
            r"replace(?:s|d|ing)? (?:artists|creators|jobs)|"
            r"侵权|抄袭|盗用|盗图|替代画师|替代艺术家|抢饭碗)",
            re.I,
        ),
    ),
    (
        "accept_ai",
        re.compile(
            r"(love (?:this |the )?ai|ai (?:is|was) (?:great|awesome|helpful|better)|"
            r"好用|真好用|方便多了|喜欢这个\s*ai|节省了)",
            re.I,
        ),
    ),
)


def log(message: str) -> None:
    print(message, flush=True)


def plain(text: str | None) -> str:
    if not text:
        return ""
    if "<" not in text:
        return text.strip()
    return re.sub(r"\s+", " ", TAG_RE.sub(" ", text)).strip()


def disclosure_group(text: str | None) -> str:
    raw = text or ""
    if not raw.strip():
        return "unknown"
    deny = admit = False
    for sentence in SENT_RE.split(raw):
        denied = DENY.search(sentence) is not None
        admitted = ADMIT.search(sentence) is not None
        if denied:
            deny = True
        if admitted and not denied:
            admit = True
    if deny and admit:
        return "mixed"
    if deny:
        return "verified_nonuse"
    return "disclosed"


def reaction_labels(text: str) -> list[str]:
    if not text:
        return []
    return [name for name, pattern in REACTIONS if pattern.search(text)]


def connect(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


class Parts:
    def __init__(self, source: str) -> None:
        self.directory = ROOT / "data" / source
        self.directory.mkdir(parents=True, exist_ok=True)
        self.index = 0
        self.size = 0
        self.handle = None
        self.rows = 0

    def write(self, row: dict) -> None:
        payload = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
        if self.handle is None or (self.size and self.size + len(payload) > PART_LIMIT):
            self._rotate()
        self.handle.write(payload)
        self.size += len(payload)
        self.rows += 1

    def _rotate(self) -> None:
        if self.handle is not None:
            self.handle.close()
        path = self.directory / f"part-{self.index:03d}.jsonl"
        self.index += 1
        self.handle = path.open("wb")
        self.size = 0

    def close(self) -> None:
        if self.handle is not None:
            self.handle.close()
            self.handle = None


class Tally:
    def __init__(self) -> None:
        self.rows = Counter()
        self.disclosure = Counter()
        self.reactions = Counter()
        self.unlabeled_text = Counter()

    def add(self, source: str, kind: str, group: str, labels: list[str]) -> None:
        self.rows[source] += 1
        self.disclosure[f"{source}|{group}"] += 1
        if kind == "text_reaction" and not labels:
            self.unlabeled_text[source] += 1
        for label in labels:
            self.reactions[f"{source}|{label}"] += 1

    def as_dict(self) -> dict:
        return {
            "rows": dict(self.rows),
            "disclosure": dict(self.disclosure),
            "reactions": dict(self.reactions),
            "unlabeled_text": dict(self.unlabeled_text),
            "rows_total": sum(self.rows.values()),
        }


def emit(parts: Parts, tally: Tally, source: str, row: dict) -> None:
    parts.write(row)
    tally.add(source, row["record_kind"], row["disclosure"], row["reactions"])
    if parts.rows % 250000 == 0:
        log(f"{source} {parts.rows}")


def export_steam(tally: Tally) -> None:
    conn = connect(CORPUS / "data" / "steam_ai" / "steam_ai.sqlite")
    groups = {}
    for appid, text, process, live in conn.execute(
        "SELECT appid, disclosure_text, process, live_during_play FROM disclosures"
    ):
        groups[appid] = (disclosure_group(text), process or "", live or "")
    parts = Parts("steam")
    for appid, rec_id, language, review, voted_up in conn.execute(
        "SELECT appid, recommendationid, language, review, voted_up FROM reviews"
    ):
        group, ai_use, live = groups.get(appid, ("unknown", "", ""))
        text = plain(review)
        emit(
            parts,
            tally,
            "steam",
            {
                "source": "steam",
                "id": rec_id,
                "record_kind": "text_reaction",
                "disclosure": group,
                "ai_use": ai_use,
                "live_during_play": live,
                "language": language,
                "recommended": bool(voted_up),
                "reactions": reaction_labels(text),
                "text": text,
            },
        )
    parts.close()
    log(f"steam done {parts.rows}")


def export_reddit_art(tally: Tally) -> None:
    conn = connect(CORPUS / "social" / "reddit_art" / "reddit_art.sqlite")
    parts = Parts("reddit")
    for rec_id, subreddit, title, body, score in conn.execute(
        "SELECT id, subreddit, title, selftext, score FROM posts"
    ):
        text = plain(f"{title or ''}\n{body or ''}")
        emit(
            parts,
            tally,
            "reddit",
            {
                "source": "reddit",
                "id": rec_id,
                "record_kind": "text_reaction",
                "disclosure": "unknown",
                "subreddit": subreddit,
                "score": score,
                "reactions": reaction_labels(text),
                "text": text,
            },
        )
    for rec_id, subreddit, body, score in conn.execute(
        "SELECT id, subreddit, body, score FROM comments"
    ):
        text = plain(body)
        emit(
            parts,
            tally,
            "reddit",
            {
                "source": "reddit",
                "id": rec_id,
                "record_kind": "text_reaction",
                "disclosure": "unknown",
                "subreddit": subreddit,
                "score": score,
                "reactions": reaction_labels(text),
                "text": text,
            },
        )
    parts.close()
    log(f"reddit done {parts.rows}")


def export_reddit_jsonl(tally: Tally) -> None:
    parts = Parts("reddit_other")
    base = CORPUS / "social" / "reddit"
    for line in (base / "posts.jsonl").open(encoding="utf-8"):
        item = json.loads(line)
        text = plain(f"{item.get('title') or ''}\n{item.get('selftext') or ''}")
        emit(
            parts,
            tally,
            "reddit_other",
            {
                "source": "reddit_other",
                "id": item.get("id"),
                "record_kind": "text_reaction",
                "disclosure": "unknown",
                "subreddit": item.get("subreddit"),
                "topic": item.get("topic"),
                "score": item.get("score"),
                "reactions": reaction_labels(text),
                "text": text,
            },
        )
    for line in (base / "comments.jsonl").open(encoding="utf-8"):
        item = json.loads(line)
        text = plain(item.get("body"))
        emit(
            parts,
            tally,
            "reddit_other",
            {
                "source": "reddit_other",
                "id": item.get("id"),
                "record_kind": "text_reaction",
                "disclosure": "unknown",
                "subreddit": item.get("subreddit"),
                "topic": item.get("topic"),
                "score": item.get("score"),
                "reactions": reaction_labels(text),
                "text": text,
            },
        )
    parts.close()
    log(f"reddit_other done {parts.rows}")


def export_simple_text(
    tally: Tally,
    source: str,
    path: Path,
    sql: str,
    builder,
    parts: Parts | None = None,
) -> Parts:
    conn = connect(path)
    own = parts is None
    if own:
        parts = Parts(source)
    for record in conn.execute(sql):
        emit(parts, tally, source, builder(record))
    if own:
        parts.close()
        log(f"{source} done {parts.rows}")
    return parts


def main() -> None:
    tally = Tally()
    export_steam(tally)
    export_reddit_art(tally)
    export_reddit_jsonl(tally)
    export_simple_text(
        tally,
        "discourse",
        CORPUS / "social" / "discourse" / "discourse_ai.sqlite",
        "SELECT forum, id, text, score FROM posts",
        lambda record: {
            "source": "discourse",
            "id": f"{record[0]}:{record[1]}",
            "record_kind": "text_reaction",
            "disclosure": "unknown",
            "forum": record[0],
            "score": record[3],
            "reactions": reaction_labels(plain(record[2])),
            "text": plain(record[2]),
        },
    )
    export_simple_text(
        tally,
        "mastodon",
        CORPUS / "social" / "mastodon" / "mastodon_ai.sqlite",
        "SELECT instance, status_id, tag, text, favourites FROM posts",
        lambda record: {
            "source": "mastodon",
            "id": f"{record[0]}:{record[1]}",
            "record_kind": "text_reaction",
            "disclosure": "unknown",
            "tag": record[2],
            "favourites": record[4],
            "reactions": reaction_labels(plain(record[3])),
            "text": plain(record[3]),
        },
    )
    export_simple_text(
        tally,
        "hackernews",
        CORPUS / "social" / "hn" / "hn_ai.sqlite",
        "SELECT object_id, text, query FROM comments",
        lambda record: {
            "source": "hackernews",
            "id": record[0],
            "record_kind": "text_reaction",
            "disclosure": "unknown",
            "query": record[2],
            "reactions": reaction_labels(plain(record[1])),
            "text": plain(record[1]),
        },
    )
    export_simple_text(
        tally,
        "bluesky",
        CORPUS / "social" / "bluesky" / "bluesky_ai.sqlite",
        "SELECT uri, text, like_count FROM posts",
        lambda record: {
            "source": "bluesky",
            "id": record[0],
            "record_kind": "text_reaction",
            "disclosure": "unknown",
            "likes": record[2],
            "reactions": reaction_labels(plain(record[1])),
            "text": plain(record[1]),
        },
    )
    se_parts = Parts("stackexchange")
    export_simple_text(
        tally,
        "stackexchange",
        CORPUS / "social" / "stackexchange" / "stackexchange_ai.sqlite",
        "SELECT site, question_id, title, body, score, license FROM questions",
        lambda record: {
            "source": "stackexchange",
            "id": f"{record[0]}:q:{record[1]}",
            "record_kind": "text_reaction",
            "disclosure": "unknown",
            "score": record[4],
            "license": record[5],
            "reactions": reaction_labels(plain(f"{record[2] or ''}\n{record[3] or ''}")),
            "text": plain(f"{record[2] or ''}\n{record[3] or ''}"),
        },
        parts=se_parts,
    )
    export_simple_text(
        tally,
        "stackexchange",
        CORPUS / "social" / "stackexchange" / "stackexchange_ai.sqlite",
        "SELECT site, answer_id, body, score, license FROM answers",
        lambda record: {
            "source": "stackexchange",
            "id": f"{record[0]}:a:{record[1]}",
            "record_kind": "text_reaction",
            "disclosure": "unknown",
            "score": record[3],
            "license": record[4],
            "reactions": reaction_labels(plain(record[2])),
            "text": plain(record[2]),
        },
        parts=se_parts,
    )
    export_simple_text(
        tally,
        "stackexchange",
        CORPUS / "social" / "stackexchange" / "stackexchange_ai.sqlite",
        "SELECT site, comment_id, body, score, license FROM comments",
        lambda record: {
            "source": "stackexchange",
            "id": f"{record[0]}:c:{record[1]}",
            "record_kind": "text_reaction",
            "disclosure": "unknown",
            "score": record[3],
            "license": record[4],
            "reactions": reaction_labels(plain(record[2])),
            "text": plain(record[2]),
        },
        parts=se_parts,
    )
    se_parts.close()
    log(f"stackexchange done {se_parts.rows}")
    export_itch(tally)
    export_simple_text(
        tally,
        "deviantart",
        CORPUS / "social" / "deviantart" / "deviantart_ai.sqlite",
        "SELECT guid, title, description, query FROM deviations",
        lambda record: {
            "source": "deviantart",
            "id": record[0],
            "record_kind": "work_listing",
            "disclosure": "disclosed",
            "query": record[3],
            "reactions": reaction_labels(plain(f"{record[1] or ''}\n{record[2] or ''}")),
            "text": plain(f"{record[1] or ''}\n{record[2] or ''}"),
        },
    )
    export_simple_text(
        tally,
        "civitai",
        CORPUS / "social" / "civitai" / "civitai_ai.sqlite",
        """
        SELECT id, like_count, heart_count, laugh_count, cry_count, dislike_count,
               comment_count, nsfw_level, base_model
        FROM images
        """,
        lambda record: {
            "source": "civitai",
            "id": record[0],
            "record_kind": "image_engagement",
            "disclosure": "disclosed",
            "reactions": [],
            "likes": record[1],
            "hearts": record[2],
            "laughs": record[3],
            "cries": record[4],
            "dislikes": record[5],
            "comments": record[6],
            "nsfw_level": record[7],
            "base_model": record[8],
        },
    )
    export_simple_text(
        tally,
        "aibooru",
        CORPUS / "social" / "aibooru" / "aibooru_ai.sqlite",
        """
        SELECT id, rating, score, up_score, down_score, fav_count, model_tags
        FROM posts
        """,
        lambda record: {
            "source": "aibooru",
            "id": record[0],
            "record_kind": "image_engagement",
            "disclosure": "disclosed",
            "reactions": [],
            "rating": record[1],
            "score": record[2],
            "up": record[3],
            "down": record[4],
            "favorites": record[5],
            "model_tags": record[6],
        },
    )
    summary = tally.as_dict()
    summary["method"] = "keyword reactions; disclosure from creator text or catalog"
    (ROOT / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    log("SUMMARY " + json.dumps(summary["rows"], ensure_ascii=False))
    log(f"TOTAL {summary['rows_total']}")


def export_itch(tally: Tally) -> None:
    conn = connect(CORPUS / "social" / "itch" / "itch_ai.sqlite")
    feeds: dict[str, set[str]] = {}
    for url, feed in conn.execute("SELECT url, feed FROM sources"):
        feeds.setdefault(url, set()).add(feed)
    groups = {}
    for url, names in feeds.items():
        nonuse = any(name.startswith("no-ai") for name in names)
        used = any(not name.startswith("no-ai") for name in names)
        if nonuse and used:
            groups[url] = "mixed"
        elif nonuse:
            groups[url] = "verified_nonuse"
        elif used:
            groups[url] = "disclosed"
        else:
            groups[url] = "unknown"
    parts = Parts("itch")
    for url, comment_id, body in conn.execute(
        "SELECT game_url, comment_id, body FROM comments"
    ):
        text = plain(body)
        emit(
            parts,
            tally,
            "itch",
            {
                "source": "itch",
                "id": f"{url}#{comment_id}",
                "record_kind": "text_reaction",
                "disclosure": groups.get(url, "unknown"),
                "reactions": reaction_labels(text),
                "text": text,
            },
        )
    parts.close()
    log(f"itch done {parts.rows}")


if __name__ == "__main__":
    main()
