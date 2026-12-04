"""Push a notification when a federal government stream goes live.

Each run asks api2 which streams are live right now (/streams/place with no
location, which is the national federal bodies only: the server can't know a
reader's city). A stream that has just gone live gets ONE push, sent to the
people who follow its branch or topic; while it stays live it never fires
again. A stream that drops out of the live list is remembered for
FORGET_AFTER (2 hours) before it is forgotten, so a brief gap in the API's
answer doesn't announce a still-running hearing a second time. A new
broadcast has a new video id, so it always gets its own push.

Which branch and topic: stream_topics.classify(), keyword rules on the
government, channel and stream names. "Senate Armed Services Committee" is
Legislative and Defense, so the push goes to everyone following either (one
push per phone, through an FCM condition). Streams that match neither are
skipped. Continuous (24/7) streams are skipped too: they are always live, so
"went live" means nothing for them. That covers streams the API flags as
continuous, plus webcams it doesn't ("[V2cam] Kilauea volcano") and anything
live for 12 hours or more (is_continuous).

The push:

    [US flag] Defense: Live now - U.S. Senate Committee on Armed Services
    Hearing to Receive Testimony on the Posture of the Department of the Navy

Its data has type "stream" and the stream itself, so a tap opens the player
in the app directly (PushNotificationRouter), not a topic page.

These pushes are separate from the topic rotation in poll_api_feeds.py: a
stream goes out on whichever run first sees it live.

State: stream_state.json next to this script, the video ids already
announced and still live. The first run only records what is live already,
so turning this on doesn't announce every hearing in progress.

    python poll_streams.py --list           # every live stream and its branch/topic; sends nothing
    python poll_streams.py --dry-run        # show what would be sent; change nothing
    python poll_streams.py                  # testing: pushes go to the test topic
    python poll_streams.py --live           # real users
    python poll_streams.py --live --token <FCM token>   # the live pushes, to one phone only
    python poll_streams.py --force <video id>          # testing: push this live stream to the test
                                                       # topic now, even a 24/7 one; saves nothing

Cron, every 2 minutes (api2 re-checks stream status every 2 minutes, so a
new stream is caught as soon as it can be seen):

    */2 * * * * cd /root/gov_glance_notifications/src && ../env/bin/python poll_streams.py --live >> streams.log 2>&1

A run with nothing new logs nothing, so streams.log only grows when a stream
is announced, a send fails, or the API can't be reached.
"""
import argparse
import fcntl
import json
import logging
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from notify import InitFirebaseApp, SendFcmMessage
from poll_api_feeds import SSL_CONTEXT, clip
from push_topics import build_push_topic, country_flag
from send_notifications import TEST_TOPIC
from stream_topics import classify, government_name

log = logging.getLogger("poll_streams")

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(HERE, "stream_state.json")

API2_BASE = os.environ.get("API2_BASE", "https://api2.govglance.org").rstrip("/")
STREAMS_LIMIT = 100        # live streams asked for; the endpoint doesn't page
REQUEST_TIMEOUT = 20       # seconds
TITLE_MAX = 110            # characters in the title before "..."
BODY_MAX = 160             # characters of the stream title before "..."
CONTINUOUS_MINUTES = 12 * 60     # live this long: a 24/7 feed, not an event
WEBCAM_TITLE = re.compile(r"\[[^\]]*cam\]|\bwebcam\b|\blive ?cam\b|\blive (?:high-definition |hd )?views\b", re.IGNORECASE)
FORGET_AFTER = timedelta(hours=2)  # how long an announced stream is remembered after it stops showing as live


def fetch_live_streams():
    """The streams live right now, federal only (no location sent)."""
    url = f"{API2_BASE}/streams/place?{urlencode({'limit': STREAMS_LIMIT})}"
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "govglance-notifier"})
    with urlopen(request, timeout=REQUEST_TIMEOUT, context=SSL_CONTEXT) as response:
        data = json.loads(response.read().decode("utf-8"))
    section = (data or {}).get("live") or {}
    rows = section.get("results") if isinstance(section, dict) else None
    return [row for row in (rows or []) if isinstance(row, dict) and row.get("video_id")]


def is_continuous(stream):
    """A 24/7 feed rather than an event: flagged by the API, a webcam, or live for 12+ hours."""
    if stream.get("continuous"):
        return True
    if WEBCAM_TITLE.search(str(stream.get("title") or "")):
        return True
    minutes = stream.get("live_minutes")
    return isinstance(minutes, (int, float)) and minutes >= CONTINUOUS_MINUTES


def load_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as handle:
            state = json.load(handle)
    except FileNotFoundError:
        return None
    state.setdefault("live", {})
    return state


def save_state(state):
    tmp = f"{STATE_PATH}.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=1)
    os.replace(tmp, STATE_PATH)


def fcm_target(labels, test_topic):
    """(topic, condition) for the push: one FCM topic, or a condition over several.

    A condition sends one push to a phone following any of the topics, so a
    reader who follows both Legislative and Defense gets it once.
    """
    if test_topic:
        return test_topic, None
    topics = sorted({build_push_topic(label, "us") for label in labels if label} - {None})
    if not topics:
        return None, None
    if len(topics) == 1:
        return topics[0], None
    return None, " || ".join(f"'{topic}' in topics" for topic in topics)


def stream_data(stream, groups):
    """FCM data: type "stream" and what the app's player needs (StreamPlayerModal)."""
    channel = stream.get("channel") or {}
    linked = channel.get("linked_from") or {}
    values = {
        "type": "stream",
        "video_id": stream.get("video_id"),
        "title": stream.get("title"),
        "embed_url": stream.get("embed_url"),
        "embeddable": "true" if stream.get("embeddable") else "false",
        "watch_url": stream.get("watch_url"),
        "status": stream.get("status") or "live",
        "scope": stream.get("scope"),
        "thumbnail": stream.get("thumbnail"),
        "government": government_name(stream),
        "channel_title": channel.get("title"),
        "page": linked.get("page"),
        "branch": groups.get("branch"),
        "topic": groups.get("topic"),
    }
    return {key: "" if value is None else str(value) for key, value in values.items()}


def build_stream_message(stream, groups, test_topic):
    label = groups.get("topic") or groups.get("branch")
    topic, condition = fcm_target([groups.get("branch"), groups.get("topic")], test_topic)
    if not (topic or condition):
        return None
    who = government_name(stream) or "Government stream"
    message = SendFcmMessage(
        # Federal streams only, so always the US flag.
        notification_title=clip(f"{country_flag('us')} {label}: Live now - {who}", TITLE_MAX),
        body=clip(stream.get("title") or "", BODY_MAX),
        topic=topic,
        condition=condition,
        image=stream.get("thumbnail"),
        data=stream_data(stream, groups),
    )
    return message


def main():
    parser = argparse.ArgumentParser(description="Push a notification when a federal stream goes live.")
    parser.add_argument("--live", action="store_true",
                        help=f"send to the real topics (default: the test topic {TEST_TOPIC})")
    parser.add_argument("--dry-run", action="store_true", help="show what would be sent; send and save nothing")
    parser.add_argument("--token", default=None, help="send to this one device only; saves nothing")
    parser.add_argument("--force", default=None, metavar="VIDEO_ID",
                        help="testing: push this live stream now (to the test topic, or --token), "
                             "even if continuous or already announced; saves nothing")
    parser.add_argument("--list", action="store_true",
                        help="print every live stream with its branch and topic, then stop")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

    if args.list:
        for stream in fetch_live_streams():
            groups = classify(stream)
            flag = " (continuous, skipped)" if is_continuous(stream) else ""
            print(f"{stream['video_id']:<12} {str(groups['branch'] or '-'):<12} {str(groups['topic'] or '-'):<16} "
                  f"{(government_name(stream) or '?')[:40]:<40} {clip(stream.get('title'), 70)}{flag}")
        return 0

    if args.force:
        stream = next((row for row in fetch_live_streams() if row["video_id"] == args.force), None)
        if stream is None:
            log.error("%s isn't live right now; pick one from --list", args.force)
            return 1
        groups = classify(stream)
        if not (groups["branch"] or groups["topic"]):
            groups = {"branch": "Executive", "topic": None}  # testing only: any label will do
        message = build_stream_message(stream, groups, None if args.live else TEST_TOPIC)
        if args.token:
            message.token = args.token
        InitFirebaseApp()
        if message.send_notification(raise_on_error=False):
            log.info("Forced to %s: %s | %s", args.token and "device" or message.topic or message.condition,
                     message.notification_title, message.body)
            return 0
        return 1

    lock = open(f"{STATE_PATH}.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log.warning("Another run is in progress; exiting")
        return 0

    try:
        live = fetch_live_streams()
    except Exception as error:  # network or API failure: try again next run
        log.error("Could not fetch live streams: %s", error)
        return 1

    state = load_state()
    first_run = state is None
    if first_run:
        state = {"live": {}}
    now_time = datetime.now(timezone.utc)
    now = now_time.isoformat(timespec="seconds")
    live_ids = {stream["video_id"] for stream in live}

    # An announced stream that is live again is marked as seen; one that has
    # dropped out of the list is kept for FORGET_AFTER, then forgotten. Keeping
    # it a while means a stream missing from one answer isn't announced again
    # when it comes back.
    ended = []
    for video_id, record in list(state["live"].items()):
        if video_id in live_ids:
            record.pop("gone_since", None)
            continue
        gone_since = record.setdefault("gone_since", now)
        try:
            gone_time = datetime.fromisoformat(gone_since)
        except ValueError:
            gone_time = now_time
        if now_time - gone_time >= FORGET_AFTER:
            state["live"].pop(video_id, None)
            ended.append(video_id)

    test_topic = None if args.live else TEST_TOPIC
    counts = {"sent": 0, "already": 0, "skipped": 0, "failed": 0}
    initialized = False
    firebase_ready = False

    for stream in live:
        video_id = stream["video_id"]
        if video_id in state["live"]:
            counts["already"] += 1  # still live and already announced: don't fire again
            continue
        if is_continuous(stream):
            counts["skipped"] += 1
            continue
        groups = classify(stream)
        if not (groups["branch"] or groups["topic"]):
            log.debug("No branch or topic for %r (%s); skipping", stream.get("title"), government_name(stream))
            counts["skipped"] += 1
            continue

        record = {"title": stream.get("title"), "announced_at": now, **groups}
        if first_run and not args.token:
            # Turning this on mustn't announce every hearing already in progress.
            if not args.dry_run:
                state["live"][video_id] = record
            initialized = True
            continue

        message = build_stream_message(stream, groups, test_topic)
        if message is None:
            counts["skipped"] += 1
            continue
        target = message.topic or message.condition
        if args.dry_run:
            print(f"  {target} <- {message.notification_title} | {message.body}")
            continue
        if args.token:
            message.token = args.token
        if not firebase_ready:
            InitFirebaseApp()
            firebase_ready = True
        if message.send_notification(raise_on_error=False):
            log.info("Sent to %s: %s | %s", target, message.notification_title, message.body)
            counts["sent"] += 1
            if not args.token:
                state["live"][video_id] = record
        else:
            log.error("Send to %s failed; it will be retried next run", target)
            counts["failed"] += 1

    if not args.dry_run and not args.token:
        save_state(state)

    if initialized:
        log.info("First run: recorded %d live stream(s) without announcing them", len(state["live"]))
    elif not (counts["sent"] or counts["failed"] or args.dry_run or args.verbose or args.token):
        return 0  # nothing new: keep streams.log quiet at a 2-minute cadence
    log.info(
        "%d live stream(s): %d sent, %d already announced, %d skipped (continuous or no topic), "
        "%d failed, %d forgotten%s",
        len(live), counts["sent"], counts["already"], counts["skipped"], counts["failed"], len(ended),
        " (dry run)" if args.dry_run else "",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())