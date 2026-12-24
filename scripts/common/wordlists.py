# SPDX-License-Identifier: AGPL-3.0-or-later
"""Everything the tools hold per language, one entry per ISO 639 code.

This is the only file under ``scripts/`` and ``prompts/`` that may hold text in
a language other than English. A language without an entry (or without one of
its keys) still works: word lists are then empty and the step that needs one
says so, and prompt examples and file labels fall back to English.

To add a language, add its entry here; no other code changes.
"""

WORDLISTS = {
    "ro": {
        # rough_cut.py: "always" is dropped when it stands alone, "repeated" only
        # when it repeats (a stutter).
        "fillers": {
            "always": ["ă", "îî", "ăă", "ăăă"],
            "repeated": ["deci", "practic"],
            # A filler word after one of these is part of the sentence.
            "meant_after": ["e", "este", "nu", "foarte", "destul", "suficient", "mai"],
            # Dropped only when it stands alone between two pauses.
            "hesitation": ["ok"],
        },
        # Phrases Whisper invents over silence (matched on the whole segment).
        "stock_phrases": [
            "Să vă mulțumim pentru vizionare!",
            "Mulțumit pentru vizionare",
            "Mulțumim pentru vizionare",
            "Vă mulțumim pentru vizionare",
            "Muzica",
            "Subtitrare",
            "Subtitrări",
        ],
        # subs_from_export.py: normalised (lower case, no diacritics).
        "subtitle_stock_phrases": [
            "muzica",
            "subtitrare",
            "subtitrari",
            "multumim pentru vizionare",
            "va multumim pentru vizionare",
            "multumit pentru vizionare",
            "sa va multumim pentru vizionare",
            "aboneaza-te",
            "nu uita sa te abonezi",
            "like si subscribe",
            "da un like",
            "apasa pe clopotel",
        ],
        # The corrections file is corrections.txt (other languages:
        # corrections_<code>.txt).
        "unsuffixed_corrections": True,
        "mock_words": [
            ["Bună", 0.0, 0.4],
            ["ziua.", 0.5, 1.0],
            ["Aceasta", 1.2, 1.7],
            ["este", 1.8, 2.1],
            ["o", 2.2, 2.3],
            ["înregistrare", 2.4, 3.2],
            ["de", 3.3, 3.5],
            ["test.", 3.6, 4.2],
        ],
        "mock_text": "Bună ziua. Aceasta este o înregistrare de test.",
        # Examples rendered into the prompts.
        "examples": {
            "ex_previous": "dacă ți-a plăcut asta, vezi și …",
            "ex_subscribe": "abonează-te să vezi X când se întâmplă",
            "ex_affiliate": "link afiliat",
            "ex_own_offer": "oferta mea",
            "ex_vague_question": "ce părere aveți?",
            "ex_chapter_title": "Introducere",
            "ex_chapter_summary": "Salut și despre ce e clipul.",
            "ex_chapter_title_2": "Demo",
            "ex_chapter_summary_2": "Prezentarea instrumentului.",
            "ex_concept_name": "Bucurie",
            "ex_concept_pose": "mâinile ridicate, cadru strâns",
            "ex_concept_emotion": "bucurie reală",
            "ex_concept_title": "AI-UL MEU",
            "ex_concept_keyword": "RULEAZĂ ACASĂ",
            "ex_emotions": "bucurie, surpriză, entuziasm, uimire, concentrare…",
            "ex_recap_title": "Un titlu scurt și concret",
            "ex_recap_description": "Prima propoziție. A doua propoziție.",
            "ex_recap_hashtags": '"#calatorie", "#munte", "#drone", "#recap", "#vara"',
            "ex_weak_openers": '"deci", "și", "dar"',
        },
        # Labels and names written into the files a person reads.
        "labels": {
            "concepts_heading": "Concepte de thumbnail",
            "confirmed_title": "Titlu confirmat",
            "concept_name": "Nume",
            "concept_pose": "Poză",
            "concept_emotion": "Emoție",
            "concept_text": "Text",
            "concept_title": "titlu",
            "concept_keyword": "cuvânt cheie",
            "concept_theme": "Temă",
            "concept_source": "Sursă",
            "clip_frame": "cadru din clip",
            "new_photo": "poză nouă",
            "title_block": "TITLU",
            "description_block": "DESCRIERE",
            "tags_block": "TAGS",
            "interval_block": "INTERVAL DIN VIDEO ORIGINAL",
            "full_clip": "Clip complet",
            "main_link": "[LINK VIDEO PRINCIPAL]",
            "candidates_heading": "SHORTURI CANDIDATE",
            "hook": "Hook",
            "reason": "Motiv",
            "daily_heading": "Rezumat pe zile",
            "daily_file": "rezumat_pe_zile.md",
            "corrected_suffix": "_corectat",
        },
    },
    "en": {
        "fillers": {
            "always": ["um", "umm", "uh", "uhh", "uhm", "erm"],
            "repeated": [],
            "meant_after": [],
            "hesitation": ["ok", "okay"],
        },
        "stock_phrases": [
            "Thanks for watching!",
            "Thank you for watching",
            "Music",
        ],
        "subtitle_stock_phrases": [
            "music",
            "subtitles",
            "subtitle",
            "thanks for watching",
            "thank you for watching",
            "subscribe",
            "like and subscribe",
        ],
        "mock_words": [
            ["Hello", 0.0, 0.4],
            ["there.", 0.45, 0.9],
            ["This", 1.3, 1.9],
            ["is", 1.95, 2.3],
            ["a", 2.35, 2.45],
            ["test", 2.4, 3.2],
            ["audio", 3.3, 3.45],
            ["recording.", 3.5, 4.2],
        ],
        "mock_text": "Hello there. This is a test audio recording.",
        "examples": {
            "ex_previous": "if you liked this, watch … too",
            "ex_subscribe": "subscribe to see X when it happens",
            "ex_affiliate": "affiliate link",
            "ex_own_offer": "my offer",
            "ex_vague_question": "what do you think?",
            "ex_chapter_title": "Introduction",
            "ex_chapter_summary": "Hello and what the clip is about.",
            "ex_chapter_title_2": "Demo",
            "ex_chapter_summary_2": "The tool in use.",
            "ex_concept_name": "Joy",
            "ex_concept_pose": "hands raised, tight framing",
            "ex_concept_emotion": "real joy",
            "ex_concept_title": "MY OWN AI",
            "ex_concept_keyword": "RUNS AT HOME",
            "ex_emotions": "joy, surprise, excitement, amazement, focus…",
            "ex_recap_title": "A short, concrete title",
            "ex_recap_description": "First sentence. Second sentence.",
            "ex_recap_hashtags": '"#travel", "#mountains", "#drone", "#recap", "#summer"',
            "ex_weak_openers": '"so", "and", "but"',
        },
        "labels": {
            "concepts_heading": "Thumbnail concepts",
            "confirmed_title": "Confirmed title",
            "concept_name": "Name",
            "concept_pose": "Pose",
            "concept_emotion": "Emotion",
            "concept_text": "Text",
            "concept_title": "title",
            "concept_keyword": "keyword",
            "concept_theme": "Theme",
            "concept_source": "Source",
            "clip_frame": "frame from the clip",
            "new_photo": "new photo",
            "title_block": "TITLE",
            "description_block": "DESCRIPTION",
            "tags_block": "TAGS",
            "interval_block": "RANGE IN THE ORIGINAL VIDEO",
            "full_clip": "Full video",
            "main_link": "[MAIN VIDEO LINK]",
            "candidates_heading": "SHORTS CANDIDATES",
            "hook": "Hook",
            "reason": "Reason",
            "daily_heading": "Daily summary",
            "daily_file": "daily_summary.md",
            "corrected_suffix": "_corrected",
        },
    },
}


def word_list(language, key):
    """The entry of one language, or None when the language has none."""
    return WORDLISTS.get(language, {}).get(key)


def all_languages(key):
    """One key of every language joined, for detectors that run on any language."""
    return [item for entry in WORDLISTS.values() for item in entry.get(key, [])]
