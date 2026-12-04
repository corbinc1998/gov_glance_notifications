"""Which branch and topic a government live stream belongs to, from its names.

api2's /streams/* results say whose stream it is (the channel, and the
official page that links it) and what it is (the title), but not which branch
or topic. This reads those names and decides, with keyword rules:

    branch  Legislative, Executive or Judicial (or None)
    topic   one of the app's topics ("Defense", "Health", ...) or None

    classify(stream) -> {"branch": "Legislative", "topic": "Defense"}

"Senate Armed Services Committee hearing" is Legislative and Defense; "White
House press briefing" is Executive with no topic; "Supreme Court oral
argument" is Judicial.

Rules are checked in order and the first match wins, so put specific phrases
before general ones ("house judiciary" before "judiciary"). Matching is on
whole words and phrases, case-insensitive. The labels must match the topic
labels in notification-feeds.json, since they pick the FCM topic.

Mirrored in the app by src/utils/streamTopics.js, which groups streams on the
Live page the same way. Change both together.
"""
import re

# Which branch. Legislative first: committee and member names often contain
# words like "justice" or "department" that would otherwise read as another
# branch.
BRANCH_RULES = [
    ("Legislative", [
        "senate", "senator", "house of representatives", "house committee",
        "house subcommittee", "u.s. house", "us house", "congress", "congressional",
        "congressman", "congresswoman", "representative", "rep.", "committee on",
        "subcommittee", "caucus", "speaker", "legislature", "legislative",
        "general assembly", "assembly", "city council", "county council",
        "council meeting", "board of supervisors", "county commission",
    ]),
    ("Judicial", [
        "supreme court", "court of appeals", "circuit court", "district court",
        "court of federal claims", "court of international trade", "tax court",
        "bankruptcy court", "oral argument", "judicial conference", "u.s. courts",
        "courts",
    ]),
    ("Executive", [
        "white house", "president", "vice president", "press briefing",
        "press secretary", "cabinet", "department of", "secretary of",
        "administration", "administrator", "agency", "bureau", "office of",
        "commission", "federal reserve", "pentagon", "nasa", "fema", "cdc", "fda",
        "nih", "epa", "noaa", "faa", "fbi", "cisa", "usda", "geological survey",
        "usgs", "governor", "mayor",
    ]),
]

# Which topic. Specific committee and agency names come first.
TOPIC_RULES = [
    ("Cyber", ["cybersecurity", "cyber", "cisa"]),
    # Agencies whose names would otherwise match a broader rule further down
    # ("International Space Station" is not Foreign Affairs).
    ("Science & Tech", [
        "nasa", "national aeronautics and space administration",
        "international space station", "national science foundation",
    ]),
    ("Environment", ["geological survey", "usgs", "volcano", "earthquake"]),
    ("Defense", [
        "armed services", "defense", "pentagon", "military", "army", "navy",
        "air force", "marine corps", "space force", "veterans", "national guard",
    ]),
    ("Spending", ["appropriations", "budget", "spending", "doge"]),
    ("Elections", ["election", "elections", "rules and administration", "house administration"]),
    ("Justice", [
        "judiciary", "justice", "attorney general", "fbi", "law enforcement",
        "homeland security", "immigration", "border",
    ]),
    ("Foreign Affairs", [
        "foreign relations", "foreign affairs", "state department",
        "department of state", "secretary of state", "international", "diplomacy",
    ]),
    ("Health", [
        "health", "hhs", "cdc", "fda", "nih", "medicare", "medicaid", "aging",
        "help committee", "health, education, labor",
    ]),
    ("Economy", [
        "ways and means", "finance", "financial services", "banking", "treasury",
        "federal reserve", "economic", "economy", "small business", "labor",
        "commerce", "trade",
    ]),
    ("Science & Tech", ["science", "technology", "nasa", "space", "artificial intelligence"]),
    ("Infrastructure", [
        "transportation", "infrastructure", "public works", "highway", "faa",
        "housing", "hud", "energy and commerce",
    ]),
    ("Environment", [
        "environment", "natural resources", "energy", "interior", "epa", "climate",
        "agriculture", "usda", "noaa", "weather", "fema",
    ]),
    ("Regulations", ["oversight", "regulation", "regulations", "regulatory"]),
]


def _pattern(phrases):
    # Whole words and phrases only, so "rep." doesn't match inside "report" and
    # "trade" doesn't match inside "tradeoff".
    parts = [r"(?<![\w])" + re.escape(phrase) + r"(?![\w])" for phrase in phrases]
    return re.compile("|".join(parts), re.IGNORECASE)


_BRANCHES = [(label, _pattern(words)) for label, words in BRANCH_RULES]
_TOPICS = [(label, _pattern(words)) for label, words in TOPIC_RULES]


def stream_text(stream):
    """The names a stream is classified by: the government, the channel and the title."""
    channel = (stream or {}).get("channel") or {}
    linked = channel.get("linked_from") or {}
    parts = [linked.get("name"), channel.get("title"), (stream or {}).get("title")]
    return " | ".join(str(part) for part in parts if part)


def government_name(stream):
    """Whose stream it is, as the app shows it (governmentName in utils/streams.js)."""
    channel = (stream or {}).get("channel") or {}
    return (channel.get("linked_from") or {}).get("name") or channel.get("title") or None


def classify(stream):
    """{"branch": ..., "topic": ...}; either may be None."""
    text = stream_text(stream)
    branch = next((label for label, pattern in _BRANCHES if pattern.search(text)), None)
    topic = next((label for label, pattern in _TOPICS if pattern.search(text)), None)
    return {"branch": branch, "topic": topic}


if __name__ == "__main__":
    samples = [
        {"title": "Full Committee Hearing: Posture of the Department of the Navy",
         "channel": {"title": "SASC", "linked_from": {"name": "U.S. Senate Committee on Armed Services"}}},
        {"title": "Press Briefing by Press Secretary",
         "channel": {"title": "The White House", "linked_from": {"name": "The White House"}}},
        {"title": "Oral Argument - Smith v. Jones",
         "channel": {"title": "SupremeCourtUS", "linked_from": {"name": "Supreme Court of the United States"}}},
        {"title": "Markup of H.R. 1234",
         "channel": {"title": "HouseJudiciary", "linked_from": {"name": "House Committee on the Judiciary"}}},
        {"title": "Hearing: Medicare Advantage",
         "channel": {"title": "Senate Finance", "linked_from": {"name": "United States Senate Committee on Finance"}}},
    ]
    for sample in samples:
        print(f"{classify(sample)}  <- {stream_text(sample)}")