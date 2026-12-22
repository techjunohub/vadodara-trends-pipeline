"""Offline self-check: python -m unittest test_tagger"""
import os
import tempfile
import unittest

from core import db, tagger

GU = "  નવું કાફે ખુલ્યું અલકાપુરીમાં ☕ #vadodara #vadodarafood\n"


class LanguageTest(unittest.TestCase):
    def test_scripts(self):
        self.assertEqual(tagger.detect_language("વડોદરામાં ઠંડી વધી"), "gujarati")
        self.assertEqual(tagger.detect_language("वडोदरा में ठंड बढ़ी"), "hindi")
        self.assertEqual(tagger.detect_language("Cold morning in Vadodara"), "english")

    def test_hashtags_mentions_urls_ignored(self):
        self.assertEqual(tagger.detect_language(GU + " @someone https://x.com/abc"), "gujarati")

    def test_real_mix_vs_stray_word(self):
        self.assertEqual(tagger.detect_language("વડોદરામાં ઠંડી વધી Winter is here in our city"), "mixed")
        self.assertEqual(tagger.detect_language("વડોદરામાં ઠંડી વધી ઘણી બધી OK"), "gujarati")

    def test_no_letters_is_other(self):
        self.assertEqual(tagger.detect_language("🔥🔥 #vadodara 123"), "other")


class NicheTest(unittest.TestCase):
    def test_keyword_hashtag_and_gujarati_suffix(self):
        self.assertEqual(tagger.classify("Best thali in town")["niche"], "food")
        self.assertEqual(tagger.classify("so good #vadodarafood")["niche"], "food")  # inside a hashtag
        self.assertEqual(tagger.classify("પોલીસે આરોપીને પકડ્યો")["niche"], "local_news")  # suffixed word
        self.assertEqual(tagger.classify("3 BHK flats, 1450 sqft")["niche"], "real_estate")

    def test_word_start_only_outside_hashtags(self):
        self.assertEqual(tagger.classify("ઉદ્યોગ ક્ષેત્રે નવી તક")["niche"], "business")
        self.assertEqual(tagger.classify("shopkeeper of the year")["niche"], "shopping_retail")
        self.assertEqual(tagger.classify("unhealthy")["niche"], "other")  # 'health' mid-word: no hit

    def test_confidence_grows_with_hits_and_drops_on_tie(self):
        one = tagger.classify("new cafe")["confidence"]
        three = tagger.classify("new cafe with pizza and burger")["confidence"]
        tie = tagger.classify("cafe gym")
        self.assertLess(one, three)
        self.assertLessEqual(three, 0.9)
        self.assertEqual((tie["niche"], tie["confidence"]), ("food", tagger.TIE_CONFIDENCE))  # KEYWORDS order

    def test_no_match_and_empty(self):
        self.assertEqual(tagger.classify("good vibes only ✨"), {"niche": "other", "language": "english",
                                                                  "confidence": 0.0})
        self.assertEqual(tagger.classify("   "), tagger.FALLBACK)
        self.assertEqual(tagger.classify(None), tagger.FALLBACK)

    def test_keyword_map_uses_closed_list(self):
        self.assertLessEqual(set(tagger.KEYWORDS), set(tagger.NICHES))
        for kws in tagger.KEYWORDS.values():
            self.assertEqual(kws, [k.lower() for k in kws])  # matching lowercases the caption


class TagTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(os.path.join(tempfile.mkdtemp(), "t.db"))
        for code, cap in [("A", GU), ("B", "gym grind 💪"), ("C", "random"), ("D", "")]:
            self.conn.execute("INSERT INTO posts (shortcode, source, caption, first_seen) VALUES (?,?,?,?)",
                              (code, "accounts_apify", cap, code))
        self.conn.commit()

    def tags(self):
        return {r["shortcode"]: dict(r) for r in self.conn.execute("SELECT * FROM tags")}

    def test_tags_all_and_is_idempotent(self):
        self.assertEqual(tagger.tag(conn=self.conn), 4)
        t = self.tags()
        self.assertEqual((t["A"]["niche"], t["A"]["language"], t["A"]["model"]), ("food", "gujarati", "rules"))
        self.assertEqual((t["B"]["niche"], t["B"]["language"]), ("fitness_health", "english"))
        self.assertEqual((t["C"]["niche"], t["C"]["confidence"]), ("other", 0.0))
        self.assertEqual((t["D"]["niche"], t["D"]["language"]), ("other", "other"))
        before = self.tags()
        self.assertEqual(tagger.tag(conn=self.conn), 0)  # re-run touches nothing
        self.assertEqual(self.tags(), before)

    def test_limit(self):
        self.assertEqual(tagger.tag(limit=1, conn=self.conn), 1)
        self.assertEqual(set(self.tags()), {"A"})  # oldest first_seen first


if __name__ == "__main__":
    unittest.main()
