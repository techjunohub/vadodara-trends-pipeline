"""Tag untagged posts with a niche + language using local rules: no API calls, no key, free.
Idempotent: posts that already have a `tags` row are never re-tagged.

language: Unicode script of the caption's letters (hashtags, @mentions and URLs ignored, since they are
          mostly Latin even on Gujarati posts). A second script with >= MIX_SHARE of the letters -> mixed.
niche:    distinct keywords hit per niche, matched against caption words (word-start, so plurals and Gujarati
          suffixes like પોલીસે still match) and inside hashtags (substring, so #vadodarafood hits 'food').
          Most hits wins; confidence grows with hits and drops to TIE_CONFIDENCE on a tie; no hit -> other.
"""
import re
from datetime import datetime, timezone

from core import db
from sources.common import HASHTAG_RE

MODEL = "rules"
NICHES = ("food", "fashion_beauty", "fitness_health", "education", "business", "real_estate", "events",
          "local_news", "entertainment", "travel", "tech", "shopping_retail", "other")
LANGUAGES = ("gujarati", "hindi", "english", "mixed", "other")
FALLBACK = {"niche": "other", "language": "other", "confidence": 0.0}

MIX_SHARE = 0.2          # second script must be at least this share of letters to count as a real mix
MIN_MIX_LETTERS = 8      # ...and at least this many letters, so one stray English word isn't "mixed"
TIE_CONFIDENCE = 0.3
SCRIPTS = {"gujarati": ("\u0a80", "\u0aff"), "hindi": ("\u0900", "\u097f")}
NOISE_RE = re.compile(r"#\S+|@\S+|https?://\S+")
WORD_SPLIT_RE = re.compile(r"[\s#@.,!?;:()\[\]{}\"'“”‘’…|/\\\-–—_+*=~]+")

# Order = tie-break priority. Latin keywords are lowercase; avoid short words that prefix unrelated ones.
KEYWORDS = {
    "real_estate": ["property", "properties", "bhk", "sqft", "sq.ft", "realty", "realestate", "real estate",
                    "apartment", "villa", "bungalow", "plot", "rera", "township", "possession", "residential",
                    "builder", "મકાન", "ફ્લેટ", "પ્લોટ", "પ્રોપર્ટી", "બંગલો", "प्रॉपर्टी", "फ्लैट", "मकान"],
    "food": ["food", "cafe", "café", "restaurant", "thali", "recipe", "kitchen", "menu", "pizza", "burger",
             "biryani", "chaat", "snack", "dessert", "sweets", "coffee", "breakfast", "lunch", "dinner",
             "buffet", "eatery", "street food", "cravings", "delicious", "tasty",
             "ભોજન", "જમવા", "નાસ્તો", "થાળી", "કાફે", "રેસ્ટોરન્ટ", "વાનગી", "સ્વાદ",
             "खाना", "स्वाद", "नाश्ता", "थाली"],
    "local_news": ["news", "breaking", "press", "police", "civic", "municipal", "vmc", "accident", "court",
                   "arrested", "mla", "mayor", "collector", "government", "govt", "election", "traffic",
                   "weather", "temperature", "સમાચાર", "પોલીસ", "અકસ્માત", "કોર્પોરેશન", "પાલિકા", "ધારાસભ્ય",
                   "સરકાર", "ચૂંટણી", "તાપમાન", "વરસાદ", "ઠંડી", "ગુનો", "समाचार", "खबर", "पुलिस", "हादसा",
                   "सरकार"],
    "fitness_health": ["gym", "fitness", "workout", "muscle", "yoga", "protein", "cardio", "health", "diet",
                       "weightloss", "exercise", "physio", "clinic", "doctor", "hospital",
                       "જીમ", "કસરત", "સ્વાસ્થ્ય", "હોસ્પિટલ", "व्यायाम", "स्वास्थ्य"],
    "fashion_beauty": ["salon", "makeup", "bridal", "beauty", "nails", "skincare", "facial", "fashion",
                       "outfit", "saree", "lehenga", "boutique", "jewel", "mehendi", "mehndi", "hairstyle",
                       "બ્યુટી", "મેકઅપ", "સાડી", "ચણિયાચોળી", "મહેંદી", "साड़ी", "मेहंदी"],
    "events": ["garba", "event", "concert", "festival", "exhibition", "expo", "jamming", "wedding",
               "sangeet", "baraat", "navratri", "celebration", "party", "tickets", "live music",
               "ગરબા", "નવરાત્રી", "ઉત્સવ", "મહોત્સવ", "કાર્યક્રમ", "લગ્ન", "મેળો", "उत्सव", "मेला",
               "कार्यक्रम"],
    "education": ["school", "college", "university", "study", "students", "admission", "course", "coaching",
                  "classes", "exam", "ielts", "શાળા", "વિદ્યાર્થી", "શિક્ષણ", "પરીક્ષા", "કોલેજ", "शिक्षा",
                  "परीक्षा"],
    "business": ["business", "startup", "entrepreneur", "industrial", "industry", "msme", "b2b",
                 "manufacturer", "exporter", "opportunities", "વ્યવસાય", "ઉદ્યોગ", "બિઝનેસ", "व्यापार"],
    "tech": ["tech", "technology", "software", "gadget", "smartphone", "iphone", "laptop", "digital", "coding",
             "innovation", "robot", "ટેકનોલોજી", "तकनीक"],
    "travel": ["travel", "trip", "tour", "trek", "wanderlust", "vacation", "holiday", "roadtrip", "mountains",
               "beach", "resort", "પ્રવાસ", "યાત્રા", "यात्रा"],
    "shopping_retail": ["sale", "offer", "discount", "shop", "store", "showroom", "collection", "shopping",
                        "mall", "order now", "સેલ", "ઓફર", "ખરીદી", "દુકાન", "खरीद"],
    "entertainment": ["movie", "film", "song", "music", "comedy", "funny", "meme", "bollywood", "actor",
                      "trailer", "dance", "kathak", "ફિલ્મ", "ગીત", "फिल्म", "गाना"],
}


def script_of(ch):
    for name, (lo, hi) in SCRIPTS.items():
        if lo <= ch <= hi:
            return name
    return "english" if ch.isalpha() and (ch.isascii() or "\u00c0" <= ch <= "\u024f") else None


def detect_language(caption):
    counts = {}
    for ch in NOISE_RE.sub(" ", caption):
        name = script_of(ch)
        if name:
            counts[name] = counts.get(name, 0) + 1
    total = sum(counts.values())
    if not total:
        return "other"
    ranked = sorted(counts.values(), reverse=True)
    if len(ranked) > 1 and ranked[1] >= MIN_MIX_LETTERS and ranked[1] / total >= MIX_SHARE:
        return "mixed"
    return max(counts, key=counts.get)


def niche_hits(caption):
    """{niche: distinct keywords hit} for niches with at least one hit."""
    text = caption.lower()
    words = [w for w in WORD_SPLIT_RE.split(text) if w]
    hashtags = [h[1:] for h in HASHTAG_RE.findall(text)]

    def hit(kw):
        if " " in kw:
            return kw in text
        return any(w.startswith(kw) for w in words) or any(kw in h for h in hashtags)

    return {niche: n for niche, kws in KEYWORDS.items() if (n := sum(1 for kw in kws if hit(kw)))}


def classify(caption):
    """Caption -> {niche, language, confidence} on the closed lists. Never raises."""
    if not (caption or "").strip():
        return dict(FALLBACK)
    language = detect_language(caption)
    hits = niche_hits(caption)
    if not hits:
        return {"niche": "other", "language": language, "confidence": 0.0}
    ranked = sorted(hits.values(), reverse=True)
    niche = max(hits, key=hits.get)  # first in KEYWORDS order on a tie
    tied = len(ranked) > 1 and ranked[0] == ranked[1]
    confidence = TIE_CONFIDENCE if tied else min(0.9, 0.3 + 0.2 * ranked[0])
    return {"niche": niche, "language": language, "confidence": round(confidence, 2)}


def write_tag(conn, shortcode, result, model):
    conn.execute(
        "INSERT OR IGNORE INTO tags (shortcode, niche, language, confidence, model, tagged_at) VALUES (?,?,?,?,?,?)",
        (shortcode, result["niche"], result["language"], result["confidence"], model,
         datetime.now(timezone.utc).isoformat()))


def tag(limit=None, conn=None):
    """Tag untagged posts (oldest first). Returns how many were tagged."""
    conn = conn or db.connect()
    sql = "SELECT shortcode, caption FROM posts WHERE shortcode NOT IN (SELECT shortcode FROM tags) ORDER BY first_seen"
    rows = conn.execute(sql + (" LIMIT ?" if limit else ""), (limit,) if limit else ()).fetchall()
    for shortcode, caption in rows:
        write_tag(conn, shortcode, classify(caption), MODEL)
    conn.commit()
    return len(rows)
